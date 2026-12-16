# Copyright (c) Guy's and St Thomas' NHS Foundation Trust & King's College London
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

ARG NGINX_VERSION
FROM nginx:${NGINX_VERSION}

# The trust's web proxy (FLIP#2549). openssl: 30-web-tls.sh makes the certificate when the site gives none.
RUN apk add --no-cache openssl

COPY custom-nginx.conf /etc/nginx/nginx.conf
# Run by the base image's entrypoint, in this order, before nginx starts.
COPY --chmod=755 30-web-tls.sh 40-web-proxy-listeners.sh 50-web-tls-reload.sh /docker-entrypoint.d/

# Fix permissions while still root: cache dirs and the pid file are created
# by the base image owned by root; the nginx user needs write access to them.
# Compose runs the image as the kit's FLIP_UID instead; either way it writes only under /tmp
# (custom-nginx.conf) and its certificate folder, /etc/nginx/tls (30-web-tls.sh).
RUN chmod 644 /etc/nginx/nginx.conf \
    && chown -R nginx:nginx /var/cache/nginx /var/log/nginx \
    && touch /run/nginx.pid \
    && chown nginx:nginx /run/nginx.pid

# Drop root privileges: the nginx user exists in the base image.
USER nginx
