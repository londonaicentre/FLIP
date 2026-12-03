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

"""Give a client the FL server re-activated its organisation back (FLIP#2158).

After the FL server restarts, a client that is still running keeps heartbeating with the token it
already holds, and NVFLARE 2.9 re-activates it without the organisation that full registration reads
from its certificate. Study registration compares that organisation, so every job submitted in a
project's study (FLIP#1678) is refused with ``Sites [...] are unknown or do not belong to org`` until the
site restarts its FL client.

NVFLARE 2.10 reads the organisation from the certificate on the client's connection
(NVIDIA/NVFlare#5900). 2.9 keeps only that certificate's name, so this component, in the server's parent
process (``flip.nvflare.server_site_config``), supplies what FLIP's provisioning already fixes: every site
of a net is issued in the server's own organisation. NVFLARE has proven the client's name before the
heartbeat is processed (its certificate on the mTLS connection, and the token the server signed), and a
re-activated client already runs jobs as that site; the organisation only gates study enrolment.

Remove this component once FLIP runs NVFLARE 2.10.
"""

from nvflare.apis.client import ClientPropKey
from nvflare.apis.event_type import EventType
from nvflare.apis.fl_component import FLComponent
from nvflare.apis.fl_context import FLContext
from nvflare.fuel.utils.admin_name_utils import is_valid_admin_client_name
from nvflare.private.fed.utils.identity_utils import get_org_from_cert, load_cert_file


class ReactivatedClientOrg(FLComponent):
    """Sets the server's organisation on each site the server holds without one.

    Args:
        server_cert (str): the server certificate's file name in the kit's ``startup`` directory.
    """

    def __init__(self, server_cert: str = "server.crt") -> None:
        super().__init__()
        self.server_cert = server_cert
        self._org: str | None = None

    def handle_event(self, event_type: str, fl_ctx: FLContext) -> None:
        if event_type != EventType.CLIENT_HEARTBEAT_PROCESSED:
            return
        try:
            self._restore(fl_ctx)
        except Exception as e:
            # This runs inside the server's heartbeat handler; raising would fail the client's heartbeat.
            self.log_error(fl_ctx, f"Could not restore a re-activated client's organisation: {e}")

    def _restore(self, fl_ctx: FLContext) -> None:
        engine = fl_ctx.get_engine()
        # Every client the server holds, not the one named in this heartbeat: the name in a heartbeat's
        # payload is the client's own claim.
        missing = [
            client
            for client in engine.get_clients()
            if not client.get_prop(ClientPropKey.ORG) and not is_valid_admin_client_name(client.name)
        ]
        if not missing:
            return
        if self._org is None:
            cert = load_cert_file(engine.get_workspace().get_file_path_in_startup(self.server_cert))
            self._org = get_org_from_cert(cert)
        if not self._org:
            raise ValueError(f"the server certificate {self.server_cert} names no organisation")
        for client in missing:
            client.set_prop(ClientPropKey.ORG, self._org)
            self.log_info(fl_ctx, f"Re-activated client {client.name}: organisation set to {self._org} (FLIP#2158)")
