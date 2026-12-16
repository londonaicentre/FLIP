###########
Deploy FLIP
###########

A production FLIP deployment has two halves:

- one **Central Hub**, run in AWS by the FLIP administrators: :doc:`deploy-flip/deploy-central-hub`;
- a **trust node** at each participating trust, on the trust's own infrastructure or inside a Trusted Research
  Environment: :doc:`deploy-flip/deploy-trust-node`.

**All traffic is outbound from the trust.** A trust node polls the Central Hub for work; no inbound port is opened on
the trust host for the hub.

Where to start:

.. list-table::
   :header-rows: 1
   :widths: 50 50

   * - You want to
     - Read
   * - Try FLIP, or develop it, on one machine
     - :doc:`deploy-flip/deploy-local-dev`
   * - Prepare a trust to join FLIP
     - :doc:`deploy-flip/trust-readiness-checklist`
   * - Install the node at a trust
     - :doc:`deploy-flip/deploy-trust-node`, then :doc:`deploy-flip/onboarding-a-trust`
   * - Run a Central Hub of your own
     - :doc:`deploy-flip/deploy-central-hub`

.. toctree::
   :maxdepth: 2

   deploy-flip/deploy-central-hub
   deploy-flip/deploy-trust-node
   deploy-flip/deploy-local-dev
