.. _trust-admin-guide:

#################################
Approving projects for your Trust
#################################

.. admonition:: Before you start
   :class: note

   You need the **Trust Admin** role for your Trust. A FLIP admin assigns it (see :ref:`assigning-a-trust-admin`).

As a **Trust Admin**, you approve or decline, on your Trust's behalf, the projects that model developers stage at
your Trust.

While your Trust has a Trust Admin, nobody at the hub can decide for it: a project uses your Trust's patients' data
only once you approve it. Apart from that, you have the same access as a ``researcher`` (see :ref:`rbac-roles`).

.. contents:: On this page
   :local:
   :depth: 1

The My Trust page
=================

Open **My Trust** from the top navigation. Its badge counts the projects awaiting your decision. The page is titled
with your Trust's name, with its code and region underneath.

A strip under the title shows your Trust at a glance:

- **FLIP node** — whether your Trust is online, a dot for each of its services and its last heartbeat. Click it for
  the side panel the Connection Status page also opens: the health, version and response time of each service. The
  federated-learning client has a row for each of the hub's FL networks, such as ``fl-client (net-1)``, with its
  backend (NVIDIA FLARE or Flower). It has no health check of its own, so its status is what that network's FL server
  sees: *Healthy* while your Trust's client is connected, *Down* when it is not. A training job can go to any of the
  networks, so a *Down* row means your Trust cannot take part in jobs sent to that network until its client
  reconnects, and your Trust shows as *Degraded* here and on the Connection Status page until then.
- **Awaiting your decision** — how many projects wait for you, and when the oldest was staged.
- **Release** — the release your Trust runs next to the one the hub runs, and whether an upgrade is waiting. Click
  it to open **Trust settings**.

Below the strip:

- **Awaiting your decision** — a card for each project staged at your Trust that you have not decided yet, with the count beside the heading.
- **Past decisions** — a table of the projects you (or the hub, before your Trust had a Trust Admin) approved or declined, with who decided and when, eight to a page. The chips beside the heading show only the *Approved* or *Declined* ones, each with its count. Click a row for its description and a link to its query.

The gear at the top right opens **Trust settings**. A dot on it means something there needs you: a kit update, a
failed upgrade, or a Trust behind the hub that will not upgrade itself.

- **Trust kit** — download the kit your Trust's node is installed from, or issue it new keys. See `Your Trust's kit`_.
- **Automatic upgrades** — the switch that lets a Kubernetes Trust upgrade itself to the hub's release when no training is running on it, with an optional maintenance window. It names who last changed it; a change marked *FLIP support* was made by a FLIP admin helping your Trust. See :ref:`admin-trust-auto-upgrade`.

Deciding on a project
=====================

.. important::

   **Before you approve**, agree the decision with your Trust's information governance team. Approving a project:

   - lets its training and evaluation jobs run at your Trust, on the cohort its query selects, frozen as it stands at
     approval;
   - for an imaging project, gives every project member an account on your Trust's XNAT, where they can view the
     project's images;
   - agrees to the trained model's release to the research team.

   What leaves your Trust is listed in :ref:`Governance and compliance <what-leaves-a-trust>`.

1. Review the project's card under **Awaiting your decision**. It shows:

   - the project's owner and description, and when it was staged
   - the size of its cohort at your Trust, or, if there is no count, the reason:

     - your Trust did not report one
     - the count was below your Trust's disclosure threshold, so it was withheld
     - your Trust could not run the query

   - whether it uses imaging; for an imaging project, a note that approving starts copying the cohort's images from
     PACS into XNAT (see :doc:`../components/component-xnat`)
   - **View query**, which opens the project's cohort query page

2. Click **Approve** or **Decline**, then confirm. The confirmation names your Trust and what follows.

Your decision applies to your Trust only; other Trusts decide in their own time.

- The project is approved as soon as one Trust approves it.
- If your Trust approves later, it joins the project then, including its existing models.

.. important::

   Once the project is approved, your decision is final.

.. figure:: ../assets/generated/gifs/flip/my-trust-approve.gif
   :align: center

   Approving a project for your Trust from the My Trust page.

Your Trust's kit
================

The kit is one encrypted file with what your Trust's node needs from the hub: its keys, the hub's settings and its
federated-learning credentials. The steps for the person who runs the node, with the command for each platform, are
on :ref:`onboarding-kit-from-ui`.

- **Download kit** saves the file and shows its passphrase once. FLIP keeps neither, so save the passphrase before
  you close the dialog. The first download creates your Trust's keys; later ones carry no keys and are safe to take
  whenever **Trust settings** shows *Update available*.
- **Issue new keys** replaces your Trust's keys and downloads a kit that carries them. The node stops connecting at
  once and stays offline until that kit is installed, so agree a time with whoever runs it. You type your Trust's
  code to confirm.

The file holds credentials. Download it on a machine you trust, pass it only to the person who runs the node, and
delete it once it is installed. Every download is recorded against your account.

Viewing a project staged at your Trust
======================================

You can open any project staged at your Trust, even if you are not a member of it. You see its details, cohort query
and results, its list of models and its imaging status.

You cannot:

- edit, stage or delete the project, or add models to it;
- open a model's own page (metrics, logs, results), which stays with the project's members;
- see projects staged only at other Trusts.
