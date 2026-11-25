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

"""The identity-provider seam: what FLIP needs from a user directory (FLIP#919).

Token *verification* is generic OIDC (:mod:`flip_api.auth.token_verifier`);
this interface covers the half that has no standard — listing, inviting,
disabling and deleting users, and reading or clearing their MFA state. One
implementation per backend (:mod:`.cognito`, :mod:`.keycloak`); the
template methods here carry the behaviour every backend shares.
"""

import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import ClassVar
from uuid import UUID

from flip_api.domain.schemas.users import CognitoUser
from flip_api.utils.logger import logger

# "Enabled" and "has MFA" are cached briefly because the token dependencies ask
# on every authenticated request. Only a yes is cached, so a user finishing
# enrolment is admitted on their very next call, and an admin disable or MFA
# reset empties the cache so it takes effect in this process at once. Another
# process still serves its cached yes until the TTL runs out.
_STATE_TTL_SECONDS = 60.0


class IdentityProvider(ABC):
    """A user directory FLIP can authenticate against.

    Every method raises the neutral exceptions in :mod:`.errors`; the
    FastAPI layer translates them (:class:`.http.HttpIdentityProvider`).
    Identifiers: ``user_id`` is the provider's stable subject (the token
    ``sub``, a UUID in every supported backend) and ``username`` its
    principal name — the email address in both FLIP realms.
    """

    backend: ClassVar[str]

    # Created on first use rather than in __init__, so a subclass that never
    # calls super().__init__() still gets a working, per-instance cache.
    _state_cache: dict[tuple[str, str], float]
    _state_cache_lock: threading.Lock

    def _cache(self) -> tuple[dict[tuple[str, str], float], threading.Lock]:
        try:
            return self._state_cache, self._state_cache_lock
        except AttributeError:
            self._state_cache = {}
            self._state_cache_lock = threading.Lock()
            return self._state_cache, self._state_cache_lock

    def _cached_yes(self, state: str, username: str, fetch: Callable[[str], bool]) -> bool:
        """Answer ``fetch(username)``, serving a recent yes from the cache."""
        cache, lock = self._cache()
        with lock:
            if cache.get((state, username), 0.0) > time.monotonic():
                return True

        answer = fetch(username)
        if answer:
            with lock:
                cache[state, username] = time.monotonic() + _STATE_TTL_SECONDS
        return answer

    def _forget_cached_states(self) -> None:
        # Everything, not one name's entries: the token dependencies cache under the token's
        # username claim, which is not always the directory name an admin action is given. Each
        # cached user costs one extra lookup.
        cache, lock = self._cache()
        with lock:
            cache.clear()
            # And a new dict: a lookup already under way holds the old one, so the answer it was
            # given before this change is stored where nobody reads it.
            self._state_cache = {}

    # --- directory -------------------------------------------------------------------------

    @abstractmethod
    def list_users(self) -> list[CognitoUser]:
        """Return every user in the directory."""

    @abstractmethod
    def get_user(self, *, user_id: UUID | None = None, email: str | None = None) -> CognitoUser:
        """Return the user with ``user_id`` or ``email``.

        Raises:
            InvalidIdentifierError: If neither identifier is given, or the given one is malformed.
            UserNotFoundError: If no user matches.
        """

    def get_username(self, user_id: UUID) -> str:
        """Return the principal name (email) of the user with ``user_id``."""
        return self.get_user(user_id=user_id).email

    @abstractmethod
    def _set_enabled(self, username: str, enabled: bool) -> None:
        """Enable or disable sign-in for ``username`` in the backend."""

    @abstractmethod
    def _fetch_enabled(self, username: str) -> bool:
        """Ask the backend whether ``username`` exists and may sign in."""

    def set_enabled(self, username: str, enabled: bool) -> None:
        """Enable or disable sign-in for ``username``, and drop this process's cached states."""
        try:
            self._set_enabled(username, enabled)
        finally:
            # Also when it raised: a timeout can follow a change the backend did apply.
            self._forget_cached_states()

    def is_enabled(self, username: str) -> bool:
        """Whether ``username`` exists and may sign in, with a yes cached briefly."""
        return self._cached_yes("enabled", username, self._fetch_enabled)

    @abstractmethod
    def create_user(self, email: str, *, suppress_invite: bool = False) -> UUID:
        """Create a user for ``email`` and return its id.

        The provider sends its own invitation (temporary password or
        set-password link) unless ``suppress_invite`` is set — operator
        tooling that sets a permanent password itself passes it.

        Raises:
            UserAlreadyExistsError: If ``email`` is already registered.
        """

    @abstractmethod
    def delete_user(self, username: str) -> None:
        """Delete ``username`` from the directory."""

    @abstractmethod
    def reset_password(self, username: str) -> None:
        """Email ``username`` a way to set a new password, re-sending the invite if they never signed in."""

    # --- MFA -------------------------------------------------------------------------------

    @abstractmethod
    def _fetch_mfa_enabled(self, username: str) -> bool:
        """Ask the backend whether ``username`` has an active TOTP credential."""

    @abstractmethod
    def _reset_mfa(self, username: str) -> None:
        """Clear ``username``'s TOTP credential and revoke their sessions."""

    def is_mfa_enabled(self, username: str) -> bool:
        """Whether ``username`` has active TOTP MFA, with positive results cached briefly."""
        return self._cached_yes("mfa", username, self._fetch_mfa_enabled)

    def reset_mfa(self, username: str) -> None:
        """Clear ``username``'s MFA and make the change visible on their next request."""
        try:
            self._reset_mfa(username)
        finally:
            self._forget_cached_states()

    # --- helpers shared by every backend --------------------------------------------------

    def filter_enabled_users(self, users: list[UUID]) -> list[UUID]:
        """Return the subset of ``users`` that exist and are enabled, warning about the rest."""
        if not users:
            return []

        user_map = {user.id: user for user in self.list_users()}
        valid_users: list[UUID] = []
        for user_id in users:
            if user_id in user_map and not user_map[user_id].is_disabled:
                valid_users.append(user_id)
            else:
                logger.warning(f"User {user_id} is either disabled or does not exist")
        return valid_users

    @abstractmethod
    def allowed_origins(self) -> list[str]:
        """The browser origins the provider trusts to sign users in — FLIP's CORS allowlist."""

    # --- operator tooling ------------------------------------------------------------------

    @abstractmethod
    def set_password(self, email: str, password: str) -> None:
        """Set a permanent password for ``email``. Never called by a router."""

    @abstractmethod
    def describe_target(self) -> str:
        """A one-line description of the directory, for interactive confirmations."""
