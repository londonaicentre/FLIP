#!/usr/bin/env bash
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
# make provision-local-trust's body (FLIP#2324); the target passes every value below as an environment variable.
#
# Run this ON the trust host. Configures the machine via Ansible (local connection) and
# downloads the FL participant kit from S3. Requires ANSIBLE_BECOME_PASS in the environment.
# The S3 kit download needs AWS credentials (fine for FLIP-team testing); for real on-prem
# trusts the participant kit is delivered to the operator out-of-band.

: "${ONPREM_ANSIBLE_DIR:?ONPREM_ANSIBLE_DIR is required (the make target passes it)}"
: "${FL_BACKEND:?FL_BACKEND is required (the make target passes it)}"
set -e

# The AWS CLI alone runs without the caller's static keys, which would override AWS_PROFILE.
aws_cli() {
  (unset AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SECURITY_TOKEN; aws "$@")
}

echo "🔧 Provisioning the on-premises Trust host (this machine)..."
uv sync
uv run ansible-galaxy install -r "${ONPREM_ANSIBLE_DIR}/requirements.yml"
if [ -z "$ANSIBLE_BECOME_PASS" ]; then
  echo ""
  echo "❌  ANSIBLE_BECOME_PASS is not set. Run this in your fish terminal first:"
  echo ""
  echo "     set -x ANSIBLE_BECOME_PASS (read -s -P 'Sudo password: ')"
  echo ""
  echo "   Then re-run this make target."
  echo ""
  exit 1
fi

echo "🔐 Authenticating sudo and creating temporary NOPASSWD entry..."
# A subshell of its own, so its trap removes the NOPASSWD entry as soon as the playbook ends.
(
  CURR_USER=$(id -un)
  sudoers=/etc/sudoers.d/flip-ansible-local
  echo "$ANSIBLE_BECOME_PASS" | sudo -S sh -c \
    "echo '$CURR_USER ALL=(ALL) NOPASSWD: ALL' > $sudoers && chmod 440 $sudoers" \
    2>/dev/null || { echo "❌  sudo authentication failed — check your password."; exit 1; }
  echo "✅ Authenticated. Running Ansible playbook..."
  trap 'sudo -n rm -f /etc/sudoers.d/flip-ansible-local' EXIT INT TERM
  set +e
  ANSIBLE_BECOME_PASS='' uv run ansible-playbook \
    -i "localhost," \
    -e ansible_connection=local \
    -e ansible_python_interpreter=/usr/bin/python3 \
    -e "fl_backend=${FL_BACKEND}" \
    "${ONPREM_ANSIBLE_DIR}/onprem.yml"
  PLAY_RC=$?
  exit $PLAY_RC
)

echo "📦 Downloading the FL participant kit for the on-prem trust from S3..."
if [ "${FL_BACKEND}" = nvflare ]; then
  [ -n "${FL_KIT_SLOT}" ] || {
    echo ""; echo "❌  FL_KIT_SLOT not found — is ${KIT_FILE_LABEL} present with FL_KIT_SLOT set?"; echo ""
    exit 1; }
  kit_root=/opt/flip/fl-kit/net-1/services/${FL_KIT_SLOT}
  # A fresh directory only this user can read: a fixed path on a shared /tmp can be prepared by another user.
  umask 077
  TRUST_KIT_DIR=$(mktemp -d "${TMPDIR:-/tmp}/${FL_KIT_SLOT}_kit.XXXXXX")
  aws_cli s3 sync \
    "s3://${AICENTRE_BUCKET_NAME}/fl-flare-participant-kits/${FL_KIT_DATE}/net-1/services/${FL_KIT_SLOT}/" \
    "$TRUST_KIT_DIR"
  echo ""
  echo "  # Deploy the ${FL_KIT_SLOT} FLARE participant kit (staged at $TRUST_KIT_DIR):"
  echo "  # \$FL_KIT_DIR is the kit root from ${KIT_FILE_LABEL} (default /opt/flip/fl-kit):"
  echo "  sudo mkdir -p ${kit_root}/startup ${kit_root}/local ${kit_root}/transfer"
  echo "  sudo rsync -av --delete $TRUST_KIT_DIR/startup/ ${kit_root}/startup/"
  echo "  sudo rsync -av --delete $TRUST_KIT_DIR/local/ ${kit_root}/local/"
  echo "  # fl-client now runs as a non-root uid (GHSA-8465) — hand the rsync'd kit back to"
  echo "  # this shell's own user so the container can read/write it:"
  echo "  sudo chown -R \$(id -u):\$(id -g) ${kit_root}"
  echo "✅ ${FL_KIT_SLOT} FLARE kit staged"
else
  [ -n "${FL_KIT_SLOT_NUMBER}" ] || {
    echo ""
    echo "❌  FL_KIT_SLOT_NUMBER not found — is ${KIT_FILE_LABEL} present with FL_KIT_SLOT_NUMBER set?"
    echo ""
    exit 1; }
  # The trust's own two files, in a directory of its own that only this user can read: the
  # prefix also holds the SuperLink's TLS key and every other slot's credential.
  umask 077 && TRUST_KIT_DIR=$(mktemp -d "${TMPDIR:-/tmp}/${KIT}_kit.XXXXXX") &&
    aws_cli s3 sync \
      "s3://${AICENTRE_BUCKET_NAME}/fl-flower-participant-kits/${FL_KIT_DATE}/net-1/" \
      "$TRUST_KIT_DIR/net-1/" \
      --exclude "*" --include "certificates/ca.crt" --include "keys/supernode_credentials_${FL_KIT_SLOT_NUMBER}" &&
    [ -s "$TRUST_KIT_DIR/net-1/certificates/ca.crt" ] &&
    [ -s "$TRUST_KIT_DIR/net-1/keys/supernode_credentials_${FL_KIT_SLOT_NUMBER}" ] || {
    echo "❌  No Flower kit for slot ${FL_KIT_SLOT_NUMBER} under fl-flower-participant-kits/${FL_KIT_DATE}/net-1/" \
      "— check FLOWER_KIT_DATE."
    exit 1; }
  echo ""
  echo "  # Deploy the Flower participant kit (staged at $TRUST_KIT_DIR):"
  echo "  # \$FL_KIT_DIR is the kit root from ${KIT_FILE_LABEL} (default /opt/flip/fl-kit);"
  echo "  # the compose mounts \$FL_KIT_DIR/net-1/{certificates,keys}:"
  echo "  sudo mkdir -p /opt/flip/fl-kit/net-1"
  echo "  sudo rsync -av --delete $TRUST_KIT_DIR/net-1/ /opt/flip/fl-kit/net-1/"
  echo "✅ Flower kit staged"
fi
echo ""
echo "✅ On-premises Trust host provisioned!"
echo ""
echo "⚠️  REMAINING MANUAL STEPS:"
echo "   1. Deploy the staged FL kit into /opt/flip (run the commands printed above)."
echo "   2. Start the trust stack (sudo: this playbook leaves the login user without docker access):"
echo "      cd ../.. && sudo -E make -C trust up-trust KIT=${KIT} HUB=${HUB}"
