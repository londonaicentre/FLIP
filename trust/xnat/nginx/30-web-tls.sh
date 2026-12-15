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

# The certificate of the trust's web UIs (FLIP#2524, #2549), run by the nginx image's entrypoint before
# nginx starts. Every listener of 40-web-proxy-listeners.sh serves it.
#
# /etc/nginx/tls is the XNAT tree's tls/ folder on Compose, a volume of its own on Kubernetes. A site's own
# certificate is in it as tls.crt and tls.key, with no self-signed.names, and is used as it is: on Compose
# `make -C trust/xnat web-tls` copies it from the kit's WEB_TLS_CERT_FILE/WEB_TLS_KEY_FILE, on Kubernetes
# it is the Secret webProxy.tls.existingSecret. With none, this makes a CA for the trust (ca.crt, to install
# on clinicians' machines) and a server certificate it signs for localhost, 127.0.0.1 and WEB_TLS_HOSTNAMES.
# A CA rather than one self-signed certificate: Python 3.13 verifies with VERIFY_X509_STRICT, which refuses
# a self-signed server certificate as its own trust anchor.
#
# The CA is name-constrained to those names, so the machines that trust it accept it for this trust's web
# UIs and nothing else, and its key, beside nginx's, is worth no more than the server key. So a change to
# the names, or a lost ca.key, makes a new CA, which clinicians must install again; a start within 30 days of
# the server certificate's expiry re-issues it under the same CA.
set -eu

dir=/etc/nginx/tls
log() { echo "30-web-tls.sh: $*"; }
remind() {
	log "WARNING: $1 Give clinicians its CA, ca.crt in this folder (xnat-data/tls/ on Compose),"
	log "         or give it the site's own: WEB_TLS_CERT_FILE and WEB_TLS_KEY_FILE in the kit on Compose,"
	log "         webProxy.tls.existingSecret on Kubernetes."
}

if [ -f "$dir/tls.crt" ] && [ -f "$dir/tls.key" ] && [ ! -f "$dir/self-signed.names" ]; then
	log "using the site's certificate"
	exit 0
fi
[ -w "$dir" ] || {
	log "ERROR: $dir holds no tls.crt and tls.key to use, and uid $(id -u) cannot write one there; nginx has no"
	log "       certificate. A Secret mounted here (webProxy.tls.existingSecret) must carry both keys."
	exit 1
}

names="$({ printf 'localhost\n127.0.0.1\n'; printf '%s\n' "${WEB_TLS_HOSTNAMES:-}" | tr ',[:blank:]' '\n'; } \
	| grep -v '^$' | sort -u | tr '\n' ',' | sed 's/,$//')"
# Each name as an X.509 general name: an IPv4 address, else a DNS name. $1 is the suffix an address
# takes (its mask, in a name constraint), $2 the prefix every name takes.
general_names() {
	printf '%s\n' "$names" | tr ',' '\n' | while read -r name; do
		case "$name" in
			*[!0-9.]*) echo "$2DNS:$name" ;;
			*) echo "$2IP:$name$1" ;;
		esac
	done | tr '\n' ',' | sed 's/,$//'
}

same_names=false
[ "$(cat "$dir/self-signed.names" 2>/dev/null)" = "$names" ] && same_names=true
if $same_names && [ -f "$dir/ca.crt" ] && [ -f "$dir/tls.crt" ] \
	&& openssl x509 -checkend 2592000 -noout -in "$dir/tls.crt" >/dev/null; then
	remind "serving the self-signed certificate (for $names)."
	exit 0
fi

umask 077
if ! $same_names || [ ! -f "$dir/ca.key" ] || [ ! -f "$dir/ca.crt" ]; then
	[ -f "$dir/ca.crt" ] && log "WARNING: the names changed (now $names): a new CA replaces the one clinicians installed."
	openssl req -x509 -new -newkey rsa:3072 -nodes -sha256 -days 3650 \
		-subj "/O=FLIP/CN=FLIP trust web CA $(date -u +%Y%m%d%H%M%S)" \
		-addext "basicConstraints=critical,CA:TRUE,pathlen:0" \
		-addext "keyUsage=critical,keyCertSign,cRLSign" \
		-addext "nameConstraints=critical,$(general_names /255.255.255.255 'permitted;')" \
		-addext "subjectKeyIdentifier=hash" \
		-keyout "$dir/ca.key" -out "$dir/ca.crt" 2>/dev/null
	chmod 644 "$dir/ca.crt"
fi

work="$(mktemp -d)"
cat > "$work/ext.cnf" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=$(general_names '' '')
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
EOF
openssl req -new -newkey rsa:2048 -nodes -subj "/O=FLIP/CN=FLIP trust web UIs" -keyout "$work/tls.key" -out "$work/tls.csr" 2>/dev/null
openssl x509 -req -sha256 -days 825 -in "$work/tls.csr" -CA "$dir/ca.crt" -CAkey "$dir/ca.key" \
	-CAcreateserial -CAserial "$work/ca.srl" -extfile "$work/ext.cnf" -out "$work/tls.crt" 2>/dev/null
cat "$work/tls.crt" "$dir/ca.crt" > "$dir/tls.crt"
mv "$work/tls.key" "$dir/tls.key"
printf '%s' "$names" > "$dir/self-signed.names"
rm -rf "$work"
remind "made a self-signed certificate for $names."
