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

FROM orthancteam/orthanc:26.11.1

# FLIP-PT-091: HTTP basic auth is always enforced. Users come from
# ORTHANC__REGISTERED_USERS, injected at runtime — compose builds it from the
# kit file's ORTHANC_USERNAME/ORTHANC_PASSWORD; k8s reads the
# orthanc-registered-users secret key. flip-entrypoint.sh refuses to start
# without a usable user map, so the image cannot boot unauthenticated (Orthanc
# would otherwise auto-register the well-known orthanc/orthanc user). The
# entrypoint also re-asserts the flag below at runtime, so an override that
# turned auth off would refuse to start rather than silently take effect.
# DICOM-Web stays disabled: nothing in FLIP issues QIDO/WADO/STOW — XNAT DQR
# pulls over plain DICOM (port 4242). Do NOT set
# ORTHANC__REMOTE_ACCESS_ALLOWED=false: it limits the HTTP server to loopback
# clients, which would break web-proxy's UI listener (another container) and
# the loopback-published port that seeding uses.
ENV ORTHANC__AUTHENTICATION_ENABLED=true

# DICOM: an AE title Orthanc does not know may not C-STORE (FLIP-SR-102). FLIP's one peer, XNAT,
# only queries and retrieves; the studies reach Orthanc by its REST API (seeding), never by C-STORE.
# A site that relays from a hospital PACS through Orthanc must register that PACS's storing AE title
# as a modality. C-FIND, C-MOVE and C-GET from an unknown AE are refused by Orthanc's own defaults.
ENV ORTHANC__DICOM_ALWAYS_ALLOW_STORE=false

COPY --chmod=0755 flip-entrypoint.sh /flip-entrypoint.sh

# The container also runs as a kit's FLIP_UID (FLIP#1731), which owns neither /etc/hostid nor
# the plugin files. The base entrypoint writes a random /etc/hostid on a container's first start
# (the image ships it as `not-generated`; the hostid keeps DCMTK's UID generation off DNS), so the
# file is made writable. Its configurator hard-links each enabled plugin into
# /usr/share/orthanc/plugins at start, which a foreign uid cannot do: the kernel's
# protected_hardlinks refuses a link to a .so it does not own, and the directory is orthanc's. It
# skips a link that already exists, so the two the base image enables by default are linked here.
# Enabling another plugin needs the image's own uid.
USER root
RUN chmod 666 /etc/hostid \
    && ln /usr/share/orthanc/plugins-available/libOrthancGdcm.so \
          /usr/share/orthanc/plugins-available/libOrthancExplorer2.so \
          /usr/share/orthanc/plugins/

# Run as the non-root orthanc user (UID 999) shipped by the base image, or as a kit's FLIP_UID.
# Every pre-start write the entrypoint performs is 999-safe: /etc/hostid is
# owned by orthanc (so the random hostid is written in place), the generated
# config is written to /tmp/orthanc.json, and /var/lib/orthanc is orthanc-owned.
# The only path that must be made 999-owned is the storage bind mount, which
# is handled at the provisioning layer (trust/Makefile's ensure_data_dirs in dev
# and on-prem, the Ansible playbooks on EC2). Running non-root from PID 1 means no capabilities
# survive into the process (no-new-privileges), so cap_add is minimal.
USER orthanc

# Setting ENTRYPOINT resets the CMD inherited from the base image — restate it
# (base 26.11.1: ENTRYPOINT ["/docker-entrypoint.sh"], CMD ["/tmp/orthanc.json"]).
ENTRYPOINT ["/flip-entrypoint.sh"]
CMD ["/tmp/orthanc.json"]
