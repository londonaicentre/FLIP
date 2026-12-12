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

# One HTTPS listener per trust web UI (FLIP#2549), run by the nginx image's entrypoint after 30-web-tls.sh.
#
# WEB_PROXY_<NAME>_UPSTREAM (host:port) switches a listener on: XNAT on 8443, Orthanc's UI on 8444, MONAI
# Label on 8445. Each app keeps its own port, so each is its own browser origin. Cookies ignore the port,
# so Orthanc and MONAI Label are sent no cookies at all: XNAT's session never reaches them.
#
# With WEB_PROXY_RESOLVER (Docker's 127.0.0.11 on Compose) an upstream is looked up per request, so nginx
# starts while one is down or not deployed, and answers 502 for it. Without one (Kubernetes) the names are
# resolved once at start: the chart enables only the listeners whose Services it renders, and nginx's
# resolver would not apply the pod's search domains to short names.
set -eu

out=/tmp/web-proxy
mkdir -p "$out"
rm -f "$out"/*.conf

listener() { # name port upstream extra-directives
	[ -n "$3" ] || return 0
	if [ -n "${WEB_PROXY_RESOLVER:-}" ]; then
		pass="resolver ${WEB_PROXY_RESOLVER} valid=10s ipv6=off;
    set \$upstream http://$3;
    proxy_pass \$upstream;"
	else
		pass="proxy_pass http://$3;"
	fi
	cat > "$out/$1.conf" <<EOF
server {
  listen $2 ssl;
  ssl_certificate     /etc/nginx/tls/tls.crt;
  ssl_certificate_key /etc/nginx/tls/tls.key;
  ssl_protocols TLSv1.2 TLSv1.3;
  # No ssl_ecdh_curve: OpenSSL 3.5's default groups put the hybrid post-quantum X25519MLKEM768 first.
  ssl_session_cache shared:web_tls_$1:10m;
  ssl_session_timeout 1h;
  # Plain HTTP sent to this port: send the browser to the same address over https.
  error_page 497 =301 https://\$http_host\$request_uri;

  location / {
    $pass
    # The apps build absolute redirects from the Host they are given and their own scheme, http, and do
    # not mark their cookies Secure.
    proxy_redirect                      http://\$http_host/ https://\$http_host/;
    proxy_cookie_flags                  ~ secure;
    proxy_set_header Host               \$http_host;
    proxy_set_header X-Real-IP          \$remote_addr;
    proxy_set_header X-Forwarded-Host   \$http_host;
    proxy_set_header X-Forwarded-Server \$host;
    proxy_set_header X-Forwarded-For    \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto  https;$4
    proxy_connect_timeout               150s;
    proxy_send_timeout                  300s;
    proxy_read_timeout                  300s;
    proxy_buffers                       4 32k;
    client_max_body_size                0;
    client_body_buffer_size             128k;
  }
}
EOF
	echo "40-web-proxy-listeners.sh: $1 on $2 -> $3"
}

# Cookies are per host, not per port: Orthanc and MONAI Label neither get XNAT's nor set their own.
no_cookies='
    proxy_set_header Cookie             "";
    proxy_hide_header Set-Cookie;'
listener xnat 8443 "${WEB_PROXY_XNAT_UPSTREAM:-}" ''
listener orthanc 8444 "${WEB_PROXY_ORTHANC_UPSTREAM:-}" "$no_cookies"
listener monailabel 8445 "${WEB_PROXY_MONAILABEL_UPSTREAM:-}" "$no_cookies"

if ! ls "$out"/*.conf >/dev/null 2>&1; then
	echo "40-web-proxy-listeners.sh: ERROR: no listener. Set WEB_PROXY_XNAT_UPSTREAM, WEB_PROXY_ORTHANC_UPSTREAM"
	echo "    or WEB_PROXY_MONAILABEL_UPSTREAM to the app's host:port."
	exit 1
fi
