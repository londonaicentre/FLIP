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

# openssl: 30-xnat-tls.sh makes the self-signed certificate when the site gives none (FLIP#2524).
RUN apk add --no-cache openssl

# Copy your custom nginx.conf into the correct location
# This will overwrite the nginx.conf included in the base image
COPY custom-nginx.conf /etc/nginx/nginx.conf
# Run by the base image's entrypoint before nginx starts.
COPY --chmod=755 30-xnat-tls.sh /docker-entrypoint.d/30-xnat-tls.sh

# Fix permissions while still root: cache dirs and the pid file are created
# by the base image owned by root; the nginx user needs write access to them.
# Compose runs the image as the kit's FLIP_UID instead and writes only under /tmp
# (custom-nginx.conf); the Helm chart runs it as nginx with its own nginx.conf.
RUN chmod 644 /etc/nginx/nginx.conf \
    && chown -R nginx:nginx /var/cache/nginx /var/log/nginx \
    && touch /run/nginx.pid \
    && chown nginx:nginx /run/nginx.pid

# Drop root privileges: the nginx user exists in the base image.
USER nginx
