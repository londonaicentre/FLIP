#!/bin/sh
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

# The XNAT web UI's certificate (FLIP#2524), run by the nginx image's entrypoint before nginx starts.
#
# /etc/nginx/tls is the trust's XNAT tls/ folder. A site's own certificate is copied in as tls.crt and
# tls.key by `make -C trust/xnat xnat-tls-install` from the kit's XNAT_TLS_CERT_FILE/XNAT_TLS_KEY_FILE,
# which also removes self-signed.names; it is used as it is. With none, this makes a CA for the trust
# (ca.crt, to give clinicians' machines) and a server certificate it signs for XNAT_TLS_HOSTNAMES, plus
# localhost and 127.0.0.1. self-signed.names records those names, and a change to them re-issues the
# server certificate under the same CA, so a CA already trusted on clinicians' machines stays valid.
# A CA rather than one self-signed certificate: Python 3.13 verifies with VERIFY_X509_STRICT, which
# refuses a self-signed server certificate as its own trust anchor.
set -eu

dir=/etc/nginx/tls
log() { echo "30-xnat-tls.sh: $*"; }

if [ -f "$dir/tls.crt" ] && [ -f "$dir/tls.key" ] && [ ! -f "$dir/self-signed.names" ]; then
	log "using the site's certificate"
	exit 0
fi
[ -w "$dir" ] || { log "ERROR: $dir is not writable by uid $(id -u); nginx has no certificate"; exit 1; }

# Each name becomes an IP or DNS subjectAltName.
names="$({ printf 'localhost\n127.0.0.1\n'; printf '%s\n' "${XNAT_TLS_HOSTNAMES:-}" | tr ',[:blank:]' '\n'; } \
	| grep -v '^$' | sort -u | tr '\n' ',' | sed 's/,$//')"
if [ -f "$dir/tls.crt" ] && [ "$(cat "$dir/self-signed.names" 2>/dev/null)" = "$names" ]; then
	log "WARNING: serving the self-signed certificate (for $names). Give clinicians its CA,"
	log "         xnat-data/tls/ca.crt in the XNAT data dir, or set XNAT_TLS_CERT_FILE and XNAT_TLS_KEY_FILE in the kit."
	exit 0
fi

umask 077
if [ ! -f "$dir/ca.key" ] || [ ! -f "$dir/ca.crt" ]; then
	log "making the trust's XNAT CA"
	openssl req -x509 -new -newkey rsa:3072 -nodes -sha256 -days 3650 \
		-subj "/O=FLIP/CN=FLIP XNAT CA $(date -u +%Y%m%d%H%M%S)" \
		-addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
		-addext "keyUsage=critical,keyCertSign,cRLSign" \
		-addext "subjectKeyIdentifier=hash" \
		-keyout "$dir/ca.key" -out "$dir/ca.crt" 2>/dev/null
	chmod 644 "$dir/ca.crt"
fi

san="$(printf '%s' "$names" | tr ',' '\n' | while read -r name; do
	case "$name" in
		*[!0-9.]*) echo "DNS:$name" ;;
		*) echo "IP:$name" ;;
	esac
done | tr '\n' ',' | sed 's/,$//')"
cn="$(printf '%s' "${XNAT_TLS_HOSTNAMES:-localhost}" | cut -d, -f1)"
work="$(mktemp -d)"
cat > "$work/ext.cnf" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$san
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF
openssl req -new -newkey rsa:2048 -nodes -subj "/O=FLIP/CN=$cn" -keyout "$work/tls.key" -out "$work/tls.csr" 2>/dev/null
openssl x509 -req -sha256 -days 825 -in "$work/tls.csr" -CA "$dir/ca.crt" -CAkey "$dir/ca.key" \
	-CAcreateserial -CAserial "$work/ca.srl" -extfile "$work/ext.cnf" -out "$work/tls.crt" 2>/dev/null
cat "$work/tls.crt" "$dir/ca.crt" > "$dir/tls.crt"
mv "$work/tls.key" "$dir/tls.key"
printf '%s' "$names" > "$dir/self-signed.names"
rm -rf "$work"
log "WARNING: made a self-signed certificate for $names. Give clinicians its CA,"
log "         xnat-data/tls/ca.crt in the XNAT data dir, or set XNAT_TLS_CERT_FILE and XNAT_TLS_KEY_FILE in the kit."
