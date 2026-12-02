#!/bin/sh
#
# Portions derived from the XNAT docker-compose project
# Copyright (c) 2020, Washington University School of Medicine
# Licensed under the BSD 2-Clause License.
# SPDX-License-Identifier: BSD-2-Clause
#
# Modifications Copyright (c) 2026,
# Guy's and St Thomas' NHS Foundation Trust & King's College London


# generate xnat config
if [ ! -f $XNAT_HOME/config/xnat-conf.properties ]; then
  cat > $XNAT_HOME/config/xnat-conf.properties << EOF
datasource.driver=$XNAT_DATASOURCE_DRIVER
datasource.url=$XNAT_DATASOURCE_URL
datasource.username=$XNAT_DATASOURCE_USERNAME
datasource.password=$XNAT_DATASOURCE_PASSWORD

hibernate.dialect=org.hibernate.dialect.PostgreSQL9Dialect
hibernate.hbm2ddl.auto=update
hibernate.show_sql=false
hibernate.cache.use_second_level_cache=true
hibernate.cache.use_query_cache=true

spring.http.multipart.max-file-size=1073741824
spring.http.multipart.max-request-size=1073741824
EOF
fi


# Initialise site preferences. The JMS listener concurrency caps bound XNAT's
# directArchive build pool: at the default (max 40) a bulk DQR cohort import
# spawns ~40 build threads that each publish events synchronously, saturating the
# Reactor EventBus ring buffer until it deadlocks — the import wedges permanently
# with everything stuck PROCESSING (FLIP#662). Capping concurrency keeps the
# event-bus producers under the buffer capacity so large imports flow steadily.
# NOTE: prefs-init.ini is applied at XNAT initialisation; for an already-running
# instance set these via the admin UI / xapi siteConfig (or DB) and restart.
cat > $XNAT_HOME/config/prefs-init.ini << EOF
[siteConfig]
defaultJmsListenerMinConcurrency=2
defaultJmsListenerMaxConcurrency=4
prearchiveOperationJmsListenerMinConcurrency=2
prearchiveOperationJmsListenerMaxConcurrency=4
EOF

if [ ! -z "$XNAT_EMAIL" ]; then
  cat >> $XNAT_HOME/config/prefs-init.ini << EOF
adminEmail=$XNAT_EMAIL
EOF
fi

# XNAT creates its built-in admin with this password when it initialises a new database, so it
# never runs on the factory admin/admin (FLIP#1569). Only a new database reads it: an existing one
# keeps the password it has. configure-xnat.sh then signs in as that admin, creates FLIP's own
# administrator (XNAT_ADMIN_USER), disables the built-in one and clears the copy of this value
# XNAT keeps in its preferences.
# The file is the xnat user's alone (the convenience copy below keeps its mode), and a password with a
# line break is refused: the rest of it would be read as further preferences.
if [ -n "$XNAT_ADMIN_PASSWORD" ]; then
  case "$XNAT_ADMIN_PASSWORD" in
    *"
"*) >&2 echo "ERROR: XNAT_ADMIN_PASSWORD contains a line break"; exit 1 ;;
  esac
  chmod 600 "$XNAT_HOME/config/prefs-init.ini"
  printf '[system]\ndefaultAdminPassword=%s\n' "$XNAT_ADMIN_PASSWORD" >> "$XNAT_HOME/config/prefs-init.ini"
fi

if [ "$XNAT_SMTP_ENABLED" = true ]; then
  cat >> $XNAT_HOME/config/prefs-init.ini << EOF
[notifications]
smtpEnabled=true
smtpHostname=$XNAT_SMTP_HOSTNAME
smtpPort=$XNAT_SMTP_PORT
smtpUsername=$XNAT_SMTP_USERNAME
smtpPassword=$XNAT_SMTP_PASSWORD
smtpAuth=$XNAT_SMTP_AUTH
EOF
fi

# A copy of the rendered configuration, for an operator reading it back out of a running
# container. /usr/local/share is root-owned in the image and this script runs as uid 1001,
# so on Snowpark Container Services the mkdir failed and, under the entrypoint's `set -e`,
# took the whole container down before Tomcat ever started (FLIP#1583, spike FLIP#1577).
#
# Two changes: the destination is configurable (XNAT_CONFIG_SHARE_DIR, which the SPCS spec
# points at a writable path), and failing to write it is a warning rather than a fatal
# error. It is a convenience copy; $XNAT_HOME/config is the file XNAT actually reads.
XNAT_CONFIG_SHARE_DIR="${XNAT_CONFIG_SHARE_DIR:-/usr/local/share/xnat}"
if mkdir -p "$XNAT_CONFIG_SHARE_DIR" 2>/dev/null; then
  find "$XNAT_HOME/config" -mindepth 1 -maxdepth 1 -type f -exec cp {} "$XNAT_CONFIG_SHARE_DIR" \; || \
    >&2 echo "WARNING: could not copy the rendered XNAT config into $XNAT_CONFIG_SHARE_DIR (continuing)"
else
  >&2 echo "WARNING: $XNAT_CONFIG_SHARE_DIR is not writable by uid $(id -u); skipping the config copy."
  >&2 echo "         Set XNAT_CONFIG_SHARE_DIR to a writable path to keep it."
fi
