#!/bin/bash
# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Selectively destroy FLIP infrastructure while preserving persistent resources
# (Cognito, Secrets Manager, S3 buckets, ACM certificates, Route53 records).
# The VPC is the platform's (LZA), never this stack's.

set -eo pipefail
source "$(dirname "$0")/utils.sh"

# The database's final snapshot follows Terraform's own rule (main.tf: skip_final_snapshot =
# environment != "prod"). The Makefile exports both HUB and TF_VAR_environment, derived from HUB; a
# TF_VAR_environment overridden away from HUB (make -e, or on the command line) would skip prod's snapshot.
case "${TF_VAR_environment:-}" in
  prod|stag)
    if [ "${HUB:-}" != "$TF_VAR_environment" ]; then
      log_error "HUB='${HUB:-}' and TF_VAR_environment='$TF_VAR_environment' disagree. Unset TF_VAR_environment."
      exit 1
    fi
    ;;
  *)
    log_error "TF_VAR_environment must be prod or stag, got '${TF_VAR_environment:-}'."
    log_error "Run it as: make destroy HUB=<stag|prod>"
    exit 1
    ;;
esac

log_info "💥 Proceeding with infrastructure destruction..."

# Step 1: Delete RDS database instance directly using AWS CLI.
# Terraform cannot destroy the DB instance cleanly due to parameter group
# dependencies; deleting it via the AWS CLI first avoids those cycles.
log_info "Step 1: Deleting RDS database instance via AWS CLI..."
DB_INSTANCE_ID=$(aws_cmd rds describe-db-instances \
  --query 'DBInstances[?DBInstanceIdentifier==`flip-database`].[DBInstanceIdentifier]' \
  --output text 2>/dev/null || echo "")

if [ -n "$DB_INSTANCE_ID" ]; then
  # Deletion protection is on in every environment (Security Hub RDS.8, FLIP#1796); lifting it is a deliberate step.
  if [ "$(aws_cmd rds describe-db-instances --db-instance-identifier "$DB_INSTANCE_ID" \
    --query 'DBInstances[0].DeletionProtection' --output text)" = "True" ]; then
    log_error "  $DB_INSTANCE_ID has deletion protection on. To destroy it, first run:"
    log_error "  aws rds modify-db-instance --db-instance-identifier $DB_INSTANCE_ID --no-deletion-protection --apply-immediately"
    exit 1
  fi
  if [ "$TF_VAR_environment" = "prod" ]; then
    FINAL_SNAPSHOT_ID="flip-database-final-$(date -u +%Y%m%d-%H%M%S)"
    SNAPSHOT_ARGS=(--final-db-snapshot-identifier "$FINAL_SNAPSHOT_ID")
    log_info "  Deleting $DB_INSTANCE_ID with final snapshot $FINAL_SNAPSHOT_ID..."
  else
    FINAL_SNAPSHOT_ID=""
    SNAPSHOT_ARGS=(--skip-final-snapshot)
    log_info "  Deleting $DB_INSTANCE_ID (no final snapshot on $TF_VAR_environment)..."
  fi
  # A refused delete (a snapshot name already taken, say) stops here, before anything else is destroyed.
  if ! DELETE_STATUS=$(aws_cmd rds delete-db-instance \
    --db-instance-identifier "$DB_INSTANCE_ID" \
    "${SNAPSHOT_ARGS[@]}" \
    --query 'DBInstance.DBInstanceStatus' --output text 2>&1); then
    log_error "  AWS refused to delete $DB_INSTANCE_ID; nothing has been destroyed:"
    log_error "  $DELETE_STATUS"
    exit 1
  fi
  log_info "  Status: $DELETE_STATUS"

  log_info "  Waiting for database deletion (this may take a few minutes)..."
  aws_cmd rds wait db-instance-deleted \
    --db-instance-identifier "$DB_INSTANCE_ID" \
    2>&1 || log_warn "  Timeout waiting for DB deletion - proceeding anyway"

  if [ -n "$FINAL_SNAPSHOT_ID" ]; then
    # stdout only: a CLI warning on stderr must not turn "available" into something else.
    SNAPSHOT_ERR=$(mktemp)
    SNAPSHOT_STATUS=$(aws_cmd rds describe-db-snapshots --db-snapshot-identifier "$FINAL_SNAPSHOT_ID" \
      --query 'DBSnapshots[0].Status' --output text 2>"$SNAPSHOT_ERR") ||
      SNAPSHOT_STATUS="describe failed: $(cat "$SNAPSHOT_ERR")"
    rm -f "$SNAPSHOT_ERR"
    if [ "$SNAPSHOT_STATUS" != "available" ]; then
      log_error "  Final snapshot $FINAL_SNAPSHOT_ID is not available ($SNAPSHOT_STATUS)."
      log_error "  Nothing else has been destroyed. Once its Status is available, run make destroy again:"
      log_error "  aws rds describe-db-snapshots --db-snapshot-identifier $FINAL_SNAPSHOT_ID"
      exit 1
    fi
    log_success "  Final snapshot $FINAL_SNAPSHOT_ID is available"
  fi

  sleep 5  # Give AWS a moment to fully cleanup
else
  log_info "  No RDS database instance found"
fi

# Step 2: Now terraform can successfully destroy parameter group and subnet group
log_info "Step 2: Destroying Terraform-managed RDS resources..."
terraform destroy -auto-approve \
  -target='module.flip_db.module.db_parameter_group.aws_db_parameter_group.this[0]' \
  -target=aws_db_subnet_group.flip_db_subnet_group \
  2>&1 | grep -v "Warning: Resource targeting is in effect" | grep -v "Warning: Applied changes may be incomplete" | grep -v "Note that the -target option is not suitable for routine use" || true

# Step 3: Destroy remaining infrastructure (EC2, security groups, IAM, etc.)
log_info "Step 3: Destroying remaining infrastructure..."

DESTROY_TARGETS=(
  -target=module.ec2_security_group
  -target=module.rds_security_group
  -target=module.alb_security_group
  -target=module.ec2_role
  -target=aws_iam_instance_profile.ec2_profile
  -target=aws_key_pair.flip_keypair
  -target=aws_instance.ec2_instance
  -target=module.ses.aws_ses_template.flip_access_request
  -target=module.ses.aws_ses_template.flip_xnat_invite
  -target=module.ses.aws_ses_template.flip_xnat_added_to_project
)

terraform destroy -auto-approve \
  "${DESTROY_TARGETS[@]}" \
  2>&1 | grep -v "Warning: Resource targeting is in effect" | grep -v "Warning: Applied changes may be incomplete" | grep -v "Note that the -target option is not suitable for routine use"

log_success "✅ Infrastructure destroyed!"
