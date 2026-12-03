# Keycloak: the local identity provider

> **Development only.** Never load this realm anywhere but a laptop: every credential in it is shared dev
> state, and `ProdSettings` refuses `AUTH_BACKEND=keycloak` at boot.

`flip-realm.json` is the FLIP development realm (FLIP#919). It is the local stand-in for the
Cognito user pool used in staging and production.

The `keycloak` service in `deploy/compose/compose.development.yml` imports it at every boot
(`start-dev --import-realm`) and keeps no volume. This file in git is therefore the whole state
of the dev identity provider.

How FLIP uses it:

- flip-api verifies Keycloak's tokens with the same generic OIDC verifier it uses for Cognito.
- flip-api administers users through Keycloak's Admin REST API
  (`flip-api/src/flip_api/auth/identity/keycloak.py`).
- The UI signs in with the OIDC password grant, so the login form is the same under both backends.

## What the realm carries

| Item | Value | Why |
|------|-------|-----|
| Realm | `flip`, email as username, TOTP-only OTP policy | Mirrors the Cognito pool: no custom attributes, no groups; roles live in the FLIP database |
| Client `flip-ui` | public, direct access grants on, redirect URIs `http://localhost:44350`–`44359` + `http://localhost:${UI_PORT}`, audience mapper `flip-api` | The browser client. Its redirect URIs double as flip-api's CORS allowlist (`IdentityProvider.allowed_origins`), the role Cognito's callback URLs play elsewhere |
| Client `flip-api-admin` | confidential, service account with `manage-users view-users query-users view-clients` | What flip-api authenticates to the Admin REST API as; its client secret is `KEYCLOAK_ADMIN_CLIENT_SECRET` <!-- pragma: allowlist secret --> |
| Users | the well-known dev identities from `flip_api/utils/constants.py`, fixed ids, password `${ADMIN_USER_PASSWORD}` | Fixed ids keep the FLIP database's role rows valid across a recreate. Demo-video users are not here: `make demo-users` creates them |
| User profile | Keycloak's default declarative profile with `firstName`/`lastName` optional (the `UserProfileProvider` component; its config is a JSON string) | FLIP keeps names in its own database and creates users with an email only. With the default required names, Keycloak's `VERIFY_PROFILE` makes the password grant answer "Account is not fully set up" for every user registered from the Admin Area, even after they set a password |

`${VAR}` placeholders resolve from the container's environment, which the compose
service sets from the hub env file (`ADMIN_USER_PASSWORD`, `KEYCLOAK_ADMIN_CLIENT_SECRET`,
`UI_PORT`). Keycloak rejects unknown top-level keys, so the file carries no comments.

The realm sets no password policy, so the import accepts any `ADMIN_USER_PASSWORD`. The FLIP
sign-in form does not: it validates the password before calling Keycloak
(`flip-ui/src/utils/forms/validation.ts`: at least 8 characters, with an uppercase letter, a
lowercase letter, a digit and a special character). A weaker value gives users that exist in
Keycloak and cannot sign in through the UI. Change the value in the env file, then recreate the
container as below.

## Editing it

`--import-realm` skips a realm that already exists, so an edit only applies to a fresh
container. Recreate it with:

```bash
make reset-keycloak    # or: make down && make up
```

Recreating the container deletes every user registered from the Admin Area since the last
import: they live only in that container.

## Admin console

The admin console is `http://localhost:${KEYCLOAK_PORT:-8180}/admin`: user `admin` (or
`KEYCLOAK_ADMIN_USERNAME`), password `KEYCLOAK_ADMIN_PASSWORD` from the hub env file. That password and
`KEYCLOAK_ADMIN_CLIENT_SECRET` have no default: `make up` mints both into the env file
(`make generate-keycloak-secrets`; `FORCE=1` rotates them). Use it for what the password grant cannot do in the app:

- enrol or clear a TOTP credential;
- reset a password.

A user registered from the Admin Area does not need the console. Dev has no mail server, so
they get `ADMIN_USER_PASSWORD` as a temporary password and choose a new one at first sign-in.
