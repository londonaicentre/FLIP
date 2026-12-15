.. _rbac-roles:

##########
User roles
##########

FLIP has four roles. In the Admin Area each user gets **one role**: choosing a new role replaces the one they hold
rather than adding to it. There is no need to stack roles, because ``admin`` and ``trust admin`` already include
everything a ``researcher`` can do.

.. note::

   If a user does hold more than one role, their permissions are the union of what each role grants.

.. contents:: On this page
   :local:
   :depth: 1

*****
Roles
*****

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Role
     - What it allows
   * - ``admin``
     - Everything a ``researcher`` can do, plus: the admin panel, user management, deployment mode, the site banner,
       unstaging projects, deleting any project, and approving projects at every trust that has no Trust Admin.
   * - ``researcher``
     - Creating FLIP projects and working on them. What they can do depends on whether they own the project or are a
       member of it (see below).
   * - ``viewer``
     - Read-only access to the projects they have been added to.
   * - ``trust admin``
     - Everything a ``researcher`` can do, plus approving or declining projects for **one trust**, chosen when the
       role is assigned (see :ref:`assigning-a-trust-admin`), downloading that trust's kit and setting its automatic
       upgrades.

Researchers
===========

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Project
     - What a researcher can do
   * - One they **own**
     - Edit the project, stage it for approval at chosen trusts, create cohort queries, create models, upload the
       models' files and start training.
   * - One they are a **member** of
     - Contribute their own models: create them, upload their files and start training. They cannot edit, stage or
       delete the project, or change other researchers' models.

Viewers
=======

Viewers can see project details, cohort query results, model metrics and training results. They cannot download
model results or model files, create or edit projects, run or save cohort queries, create or edit models, upload
model files or start training.

Viewers hold no permissions of their own. Their access comes from **project membership**: being added to a project by
its owner or an admin.

Trust Admins
============

- **Who decides a trust.** While a trust has at least one Trust Admin, only its Trust Admins approve or decline
  projects staged at it; an ``admin`` no longer can. A trust with no Trust Admin is decided by an ``admin``.
- **What they can see.** A Trust Admin can view any project staged at their trust, even one they are not a member of:
  its details, cohort query and results, its list of models and its imaging status. They cannot edit, stage or delete
  it, or add models to it. The models' own pages (metrics, logs, results) stay with the project's members.
- **Where their authority stops.** The approval right applies at their one trust only. They see nothing of projects
  staged only at other trusts and have no say over them.
- **Where they decide.** On the **My Trust** page (see :ref:`trust-admin-guide`). An ``admin`` opens the same page
  for any trust, for support: it reads a trust's requests, decides them only where the trust has no Trust Admin, and
  may change the trust's support settings, which then show the trust who changed them.
- **Their trust's kit.** A Trust Admin can download their trust's kit and issue it new keys, from the **Trust kit**
  section of the same page (see :ref:`onboarding-kit-from-ui`). An ``admin`` can do the same for any trust, from its
  card on the Connection Status page. Each download and each key change is written to the trust's audit log.

Every change to who is a trust's Trust Admin is written to that trust's audit log.

***********
Permissions
***********

.. list-table::
   :widths: 40 15 15 15 15
   :header-rows: 1

   * - Permission
     - Admin
     - Researcher
     - Viewer
     - Trust Admin
   * - Access admin panel
     - Yes
     - No
     - No
     - No
   * - Approve or decline projects
     - At trusts with no Trust Admin
     - No
     - No
     - At their own trust
   * - View projects staged at their trust (read-only)
     - Yes
     - No
     - No
     - Yes
   * - Download a trust's kit and issue it new keys
     - Yes
     - No
     - No
     - For their own trust
   * - Set a trust's automatic upgrades
     - Yes
     - No
     - No
     - For their own trust
   * - Unstage projects
     - Yes
     - No
     - No
     - No
   * - Delete any project
     - Yes
     - No
     - No
     - No
   * - Manage deployments (deployment mode)
     - Yes
     - No
     - No
     - No
   * - Manage site banner
     - Yes
     - No
     - No
     - No
   * - Manage users
     - Yes
     - No
     - No
     - No
   * - Create projects; manage projects they own (edit, stage, delete, train); contribute models and train on projects
       they are a member of
     - Yes
     - Yes
     - No
     - Yes
   * - Manage all projects, whoever owns them
     - Yes
     - No
     - No
     - No

Project membership gives different rights by role: a Researcher member can contribute models, a Viewer member can
only read. Editing, staging or deleting the project itself stays with the owner and admins, whatever the membership.

.. warning::

   **A role change does not remove project ownership.** A user who created a project keeps write access to it
   (editing, staging, deleting, submitting cohort queries) and can still download its models' results and files
   through the API, even after being demoted to Viewer. Demotion only stops
   them creating new projects, writing to projects they do not own, and adding members to their own projects.

   A project cannot be moved to another owner. To remove a former owner's access, disable their account (their
   projects stay, and admins can still manage them) or delete the project.

.. _disable-or-delete-a-user:

***************************
Disabling or deleting users
***************************

Both are in the **Danger Zone** of the user's **Edit User** panel in the Admin Area and need the *Manage users* permission. The hub refuses to
disable, enable or delete your own account. Ask another admin to do it.

.. list-table::
   :header-rows: 1
   :widths: 22 39 39

   * -
     - Disable
     - Delete
   * - When
     - Any time. Use it to suspend access.
     - Once the account is disabled (the button is greyed out until then). Use it when someone leaves or asks to be
       erased.
   * - Sign-in
     - Refused until the account is re-enabled. A user who is already signed in loses access within a minute, and
       signs in again after a re-enable.
     - The account is removed from the identity provider.
   * - Roles and project memberships
     - Kept.
     - Removed.
   * - Name, email, organisation
     - Kept.
     - The email and organisation are removed. The name is kept so that history can still say who did what.
   * - History (projects, models, approvals)
     - Shows the user's name.
     - Shows "Former user (*name*)".
   * - Undo
     - Re-enable the account.
     - Not possible. Register the person again as a new user.

The hub refuses a delete while the user still owns a project that is not deleted, or is a Trust Admin. The refusal
names the projects and trusts. Delete those projects, or move the Trust Admin to another role, then delete the user.
A project cannot be moved to another owner, so to keep a user's projects, leave the account disabled instead.

Each delete is written to the users audit trail, with the admin who made it and the user's name at the time.

*************************
Who can see whose profile
*************************

Full profiles follow the *Manage users* permission. The email lookup follows the *Create projects* permission. Neither
depends on project ownership.

.. list-table::
   :header-rows: 1
   :widths: 40 20 20 20

   * - Can read
     - Admin
     - Researcher
     - Viewer
   * - Any user's full profile (name, organisation, account status)
     - Yes
     - No
     - No
   * - Their own full profile
     - Yes
     - Yes
     - Yes
   * - Whether a given email address is registered, and its user ID
     - Yes
     - Yes
     - No

Researchers need to look up an email address when adding someone to a project. The lookup returns only the user's ID,
email address and whether the account is enabled, never their name or organisation. Without *Manage users*, nobody
can list the users.

An owner demoted to Viewer keeps write access to
their projects but can no longer add members, because Viewers are not shown the add-member form.

.. warning::

   **Accounts can still be enumerated.** The address lookup is not rate-limited per user. A Researcher who guesses
   addresses (NHS addresses are fairly predictable) can learn which ones have accounts, one address per request,
   with no cap on attempts. Each answer reveals only the ID, address and enabled flag.
