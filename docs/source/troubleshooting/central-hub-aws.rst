..  Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
    Licensed under the Apache License, Version 2.0 (the "License");
    you may not use this file except in compliance with the License.
    You may obtain a copy of the License at
        http://www.apache.org/licenses/LICENSE-2.0
    Unless required by applicable law or agreed to in writing, software
    distributed under the License is distributed on an "AS IS" BASIS,
    WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
    See the License for the specific language governing permissions and
    limitations under the License.

.. _ts-central-hub-aws:

######################
Central Hub on AWS
######################

Problems a FLIP admin meets running the Central Hub on AWS. Every command runs from the repo root on the deployment
workstation. ``HUB`` selects the environment (``stag`` or ``prod``).

Start with the deployment check. It covers resource health, connectivity, endpoints and containers:

.. code-block:: shell

   make -C deploy/aws status HUB=<env>

.. contents:: On this page
   :local:
   :depth: 2

.. seealso::

   Terraform state problems, CI and verifying which image a running task pulled are maintainer topics, kept in
   :gh:`deploy/aws/TROUBLESHOOTING.md`. Its section 5 also shows how to reach the hub database through
   the bastion.

*******************
AWS access
*******************

.. _ts-hub-sso-expired:

``Unable to locate credentials`` or ``AccessDenied`` on every ``aws`` command
==============================================================================

**Cause.** Your AWS SSO session expired.

**Fix.** Sign in again. The target picks the profile that matches ``HUB`` and uses a device code, so it works
over SSH too:

.. code-block:: shell

   make -C deploy/aws aws-login HUB=<env>

*******************
Sign-in
*******************

.. _ts-hub-login-srp:

Sign-in fails with "There was a problem logging you in" after a Terraform apply
===============================================================================

Credentials are correct (they work from the AWS CLI) and ``status`` is green. In the browser's DevTools, the
**Network** tab shows the POST to ``cognito-idp.<region>.amazonaws.com`` answered with ``400``:

.. code-block:: text

   x-amzn-ErrorType:    InvalidParameterException
   x-amzn-ErrorMessage: USER_PASSWORD_AUTH flow not enabled for this client

**Cause.** The Cognito app client and the UI bundle are out of step. The app client accepts only SRP sign-in, which the
current UI uses, but the bundle served from S3 is older. Terraform updates Cognito straight away. CI publishes the UI
only after its apply succeeds, and an ``apply`` or ``full-deploy`` run from your workstation does not rebuild it at all.

**Fix.** Rebuild and deploy the UI:

.. code-block:: shell

   make -C deploy/aws deploy-ui HUB=<env>

Wait one to three minutes for the CloudFront invalidation, then hard-refresh the sign-in page.

.. tip::

   After any apply that changes Cognito, deploy the UI too. The sign-in page shows the same generic message for
   every failure, so check the Network tab before assuming a wrong password.

*******************
FL networks
*******************

.. _ts-hub-fl-status-empty:

FL status is empty and flip-api logs ``Name or service not known`` for the FL API
=================================================================================

**Cause.** flip-api cannot resolve the FL API address in ``NET_ENDPOINTS``. On AWS, Terraform builds this value
from the service-discovery name (``fl-api-net-1.flip.local``); on a hub run with Docker Compose it must use the
Compose service name.

**Fix.**

- **On AWS:** apply Terraform and redeploy, so the hub runs with the generated value:

  .. code-block:: shell

     make -C deploy/aws apply HUB=<env>
     make -C deploy/aws deploy-centralhub HUB=<env>

- **On a Docker Compose hub:** set the Compose service name in the hub env file, then restart flip-api:

  .. code-block:: text

     NET_ENDPOINTS={"net-1":"http://fl-api-net-1:8000"}

flip-api updates the stored endpoint from ``NET_ENDPOINTS`` every time it starts, so no database change is needed.

.. _ts-hub-invalid-signature:

fl-api or fl-server crash-loops with ``LoadResult.INVALID_SIGNATURE``
=====================================================================

The same fault can show at a trust as a TLS failure: ``SSLV3_ALERT_BAD_CERTIFICATE`` or
``CERTIFICATE_VERIFY_FAILED``.

**Cause.** A participant kit that carries ``startup/signature.json`` (made by an NVIDIA FLARE provisioner older than
2.9, which signed every file; 2.9 does not sign a plain kit) fails its check if a kit file is edited afterwards. Any
kit fails if a copy mixes files from two provisioning runs (certificates beside an older ``rootCA.pem``).

**Fix.**

#. If a kit file was edited, provision the kit again with the right value (for example, to change a hostname).
   Never edit a kit after provisioning. See :gh:`fl-services/nvflare/README.md`.
#. Copy the new kit into place. Both copies clear the destination first, so no stale file survives:

   .. code-block:: shell

      make -C deploy/aws apply HUB=<env>                     # hub: FL server and FL API storage
      make -C trust/deploy/terraform/aws/ec2 stage-kit KIT=<CODE> HUB=<env> KIT_BUCKET=<bucket>   # an AWS EC2 node

.. warning::

   Do not use a node's ``make deploy`` to recopy a kit on a live trust. It is a first-install command that wipes
   its XNAT archive, and refuses a node whose XNAT holds data unless ``RESET_XNAT=1`` (see
   :ref:`admin-upgrading-sites`).

.. _ts-hub-fl-clients-lost:

Training stopped, or trusts lost their FL connection, after a hub deployment
============================================================================

**Cause.** Deploying the hub replaces the FL server. Any training run under way is lost with it: its model stays at
*Running* and its FL net stays busy, so no queued job can use that net. The trusts' FL clients reconnect on
their own.

**Prevention.** Turn on :ref:`deployment-mode` before a hub deploy and wait for the running job, if any, to finish.

**Fix.**

- For a model stuck at *Running*, click **Stop Training** on its page (:ref:`user-training`). The new FL
  server knows no such run, so this frees the net. Then start training again.
- If a trust does not reconnect, see :ref:`ts-fl-target-unreachable`.
