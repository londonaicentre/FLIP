.. _admin-project-and-user-management:

##########
FLIP admin
##########

.. important:: Everything on this page needs the ``admin`` role.

FLIP admins unstage projects, record project approval at trusts that have no Trust Admin, and run the Admin Area:
users, the site banner and deployment mode.

.. contents:: On this page
   :local:
   :depth: 2

********
Projects
********

Unstaging a project
===================

A model developer **stages** a project to ask for approval before training. Staging locks the project: neither the
project nor its cohort query can be changed.

If the project or one of its models needs changing (because the developer asks, or the approval process requires
it), the developer asks a FLIP admin to **unstage** it. That re-enables editing.

1. Open the project list.
2. Open the project.
3. Click **Unstage Project**.

.. figure:: ../assets/generated/gifs/flip/unstage-project.gif
   :align: center

   Unstaging a project.


Project approval
================

Approval itself happens offline. Once it is done, record the outcome in FLIP for each trust the project was staged
at. Each trust is approved or declined separately, in its own time. FLIP records who made each decision, when, and
whether it came from the hub or the trust, in the project's audit trail.

**Who decides a trust:**

- A trust with **no Trust Admin** is decided by a FLIP admin, on the project page or on that trust's **My Trust**
  page.
- A trust with **at least one Trust Admin** decides for itself, on its **My Trust** page (see
  :ref:`trust-admin-guide`). On the project page, a FLIP admin sees that trust's row read-only.

A FLIP admin opens **My Trust** for any trust from its **Trust** picker, to support it: the trust's project requests
(read-only where the trust has its own Trust Admin), its health, and its support settings such as
:ref:`automatic upgrades <admin-trust-auto-upgrade>`, which the admin can change. A change made this way shows the
Trust's admin who made it.

To hand a trust's decisions to the trust, or back to the hub, see :ref:`assigning-a-trust-admin`.

**Approving** a project lets training start and triggers image retrieval at each approved trust.

.. warning::

   Model developers cannot start training at a trust that has not approved the project, whether it declined or has
   not decided yet.

To record decisions:

1. Open the project page.
2. Go to the **Trust Approval** section.
3. For each trust you decide, click **Approve** or **Decline**.
4. Click **Save Trust Decisions**. The button is enabled once a decision differs from what is saved, and only the
   trusts you changed are saved.

**Trusts decide at their own pace:**

- The project counts as approved as soon as one trust approves it. Other trusts can still approve or decline later.
- A trust that approves later gets its image retrieval then. It joins the project's existing models from their next
  training run.
- Once the project is approved, a trust that has approved or declined cannot change its decision.
- If every trust declines, the project stays staged. Either change a decision and save again, or unstage the project
  so the developer can amend and re-stage it. Earlier decisions stay in the audit trail.

The example below shows a project staged at one trust being approved:

.. figure:: ../assets/generated/gifs/flip/approve-project.gif
   :align: center

   Approving a project.

**********
Admin Area
**********

The Admin Area holds the functions only admins can use: user management, the site banner and deployment mode. To
open it, click **Admin** in the left-hand navigation menu.

User management
===============

From User Management you can:

- review access requests sent from the login page;
- register new users;
- assign a user's role;
- disable, re-enable and delete accounts;
- reset passwords and MFA.

.. note::

   Each user has **one role**: selecting a role replaces the one they hold. See :ref:`rbac-roles` for the roles and
   what each can do.

Access requests
^^^^^^^^^^^^^^^

Anyone can ask for an account from the login page (see :ref:`request-access`). Each request records the email
address, full name and stated reason. Once a day, at 08:00 UTC, FLIP emails the platform's admin address a summary
with the number of new requests, and sends nothing on a day without any. The summary has no names or reasons in it.

.. tip::

   Work from the **Access Requests** queue, not the inbox. A request appears there as soon as it is submitted, and if
   a summary fails to send, the next day's covers its requests. A repeat from an address that already has a request
   pending is not saved again.

1. Click **Access Requests** in the Admin Area's side navigation.
2. Filter by status: **Pending** (the default), **Enrolled** or **Dismissed**.
3. On a pending request, click **Enroll** or **Dismiss**. **Enroll** opens the registration form with the
   requester's name and email filled in; you choose the role.

FLIP records which admin handled each request. Handled requests are kept under their new status, not deleted.

Register user
^^^^^^^^^^^^^

1. Click **Register User**.
2. Enter the new user's email address and select one role (``admin``, ``researcher`` or ``viewer``). To make
   someone a Trust Admin, register them with one of these roles first, then see :ref:`assigning-a-trust-admin`.
3. Click **Register User**.

FLIP emails the user a one-time password for their :ref:`initial-login`.

.. figure:: ../assets/generated/gifs/admin/create-user.gif
   :align: center

   Registering a new user.

View and edit a user
^^^^^^^^^^^^^^^^^^^^

Selecting a user in the user list shows them read-only: their name, organisation and email, their role, and the
projects they own or are a member of, six to a page, with a count. Each project links to its page.

Nothing on that view can be changed. Click **Edit User** to open the edit panel, which holds the name, organisation
and role, the user's projects and the **Danger Zone**. Name, organisation and role are saved together when you click
**Update User**; **Close** discards them. Removing the user from a project and the **Danger Zone** actions each ask
for confirmation and apply straight away.

Remove a user from a project
^^^^^^^^^^^^^^^^^^^^^^^^^^^^

A project's own **Edit Project** panel can only change its members while the project is a draft. To take someone
off a project at any stage:

1. Select the user in the user list and click **Edit User**.
2. Under **Projects**, click **Remove** beside the project and confirm.

The user loses access to the project on FLIP at once. Its models and history stay. A project's owner cannot be
removed from it, so an owned project shows **Owner** in place of **Remove**.

.. warning::

   For an approved project with imaging, each trust added the project's members to its XNAT project when the project
   was approved. Removing a user here does **not** take them out of those XNAT projects, and the confirmation says
   so. Ask each trust to remove them there, or disable the user, which also blocks their XNAT sign-in.

Disable, enable or delete a user
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

To revoke access, disable the account; re-enable it to restore access.

1. Select the user in the user list and click **Edit User**.
2. In the **Danger Zone**, click **Disable User**. Re-enabling works the same way.

Deleting is a second step and cannot be undone. **Delete User** stays greyed out until the account is disabled. Once
it is, click **Delete User** in the **Danger Zone** and type the user's email address to confirm. See
:ref:`disable-or-delete-a-user` for what a delete removes and what it keeps.

.. figure:: ../assets/generated/gifs/admin/user-enable-disable.gif
   :align: center

   Disabling and re-enabling a user.

Manage role
^^^^^^^^^^^

You can change a user's role at any time.

1. Select the user in the user list and click **Edit User**.
2. Open the **Role** dropdown and choose the new role (``admin``, ``researcher``, ``viewer`` or ``trust admin``).
   Each option says what the role allows.
3. Click **Update User**.

.. figure:: ../assets/generated/gifs/admin/role-assignment.gif
   :align: center

   Re-assigning a user's role.

.. _assigning-a-trust-admin:

Assigning a Trust Admin
^^^^^^^^^^^^^^^^^^^^^^^

A Trust Admin approves or declines projects for **one** trust, on its behalf, and otherwise works as a
``researcher`` (see :ref:`rbac-roles`). Appoint one when a trust wants to decide on its own projects rather than
pass its decisions to the hub.

1. Select the user in the user list (register them first if needed) and click **Edit User**.
2. In the **Role** dropdown, choose ``trust admin``.
3. In the dropdown that appears beside it, after **administers**, choose the trust.
4. Click **Update User**. The button stays disabled until a trust is chosen.
5. Check the confirmation, which shows the user's organisation and email beside the trust, and click **Make Trust
   Admin**. FLIP does not check that a user's organisation matches the trust: organisation is free text, so this
   check is yours.

From then on, only that trust's Trust Admins decide its projects, including any not decided yet; the hub no longer
can. To hand the trust's decisions back to the hub, move its last Trust Admin to another role.

- A user can administer one trust; a trust can have several Trust Admins.
- Each change is written to the trust's audit log.

.. figure:: ../assets/generated/gifs/admin/assign-trust-admin.gif
   :align: center

   Making a user the Trust Admin of one Trust.

Reset password
^^^^^^^^^^^^^^

.. tip::

   Users can reset their own password with :ref:`forgot-password` on the login page.

1. Select the user in the user list and click **Edit User**.
2. In the **Danger Zone**, click **Reset Password** and confirm.

The user is emailed a code to set a new password. A user who never completed their first sign-in is sent
their invitation again instead, with a new temporary password.

.. figure:: ../assets/generated/gifs/admin/reset-password.gif
   :align: center

   Resetting a user's password.

Reset user MFA
^^^^^^^^^^^^^^

Use this when a user has lost their authenticator device. The reset clears their authenticator (TOTP) setting and
signs them out everywhere. At their next sign-in they are taken to the MFA enrolment page to register a new one.

1. Select the user in the user list and click **Edit User**.
2. In the **Danger Zone**, click **Reset MFA** and confirm.

.. figure:: ../assets/generated/gifs/admin/reset-mfa.gif
   :align: center

   Resetting a user's MFA.

.. warning::

   You cannot reset **your own** MFA this way: the Admin Area needs a signed-in session, and you cannot sign in without
   your authenticator. Another operator with AWS access follows :ref:`deploy-central-hub-mfa-recovery`. On a local
   Keycloak stack, clear the OTP credential in the Keycloak admin console instead.

Site banner
===========

The site banner shows a message to every FLIP user. It can include a link that users follow by clicking the banner.
You can turn the banner on or off at any time.

.. figure:: ../assets/generated/gifs/admin/site-banner.gif
   :align: center

   Editing the site banner.

.. _deployment-mode:

Deployment mode
===============

**Deployment mode** turns off FLIP's core functions while a deployment or maintenance is under way. You can turn it
on or off at any time. Site banner and user management still work while it is on.

It also pauses federated training, so the Central Hub can be redeployed without killing a run:

- The FL scheduler stops picking up queued jobs. Queued jobs are kept and resume, oldest first, when deployment mode
  is turned off.
- A training run already under way finishes normally; its results upload and final status are unaffected. Only new
  jobs are held.
- Requests to start training are refused with ``503 Service Unavailable``.

Before any planned hub redeploy, including one while training is running:

1. Turn deployment mode on.
2. Wait for the current run, if any, to finish.
3. Redeploy the hub.
4. Turn deployment mode off.

The hub deploy command (``make -C deploy/aws deploy-centralhub``) prints a reminder of these steps.

.. tip::

   ``GET /fl/quiesce`` on the hub API reports whether it is safe to redeploy. Two of its fields answer that:

   - ``deployment_mode``: whether deployment mode is on;
   - ``fl_quiesced``: true when no FL net has a run that still has to finish.

.. figure:: ../assets/generated/gifs/admin/deployment-mode.gif
   :align: center

   Enabling deployment mode.
