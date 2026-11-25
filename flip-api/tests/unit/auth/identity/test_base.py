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

"""The provider-neutral behaviour every IdentityProvider inherits (FLIP#919).

Exercised through a minimal in-memory provider so the tests pin the template
methods themselves — the MFA cache, the enabled-user filter, the username
lookup — independently of any backend.
"""

from unittest.mock import patch
from uuid import UUID, uuid4

import pytest

from flip_api.auth.identity.base import IdentityProvider
from flip_api.auth.identity.errors import UserNotFoundError
from flip_api.domain.schemas.users import CognitoUser


class InMemoryProvider(IdentityProvider):
    """The smallest concrete provider: a dict of users and a set of MFA-enrolled usernames."""

    backend = "memory"

    def __init__(self, users: list[CognitoUser], mfa_enrolled: set[str] | None = None) -> None:
        self.users = {user.id: user for user in users}
        self.mfa_enrolled = mfa_enrolled or set()
        self.mfa_fetches = 0
        self.mfa_resets: list[str] = []
        self.enabled_fetches = 0

    def list_users(self) -> list[CognitoUser]:
        return list(self.users.values())

    def get_user(self, *, user_id: UUID | str | None = None, email: str | None = None) -> CognitoUser:
        for user in self.users.values():
            if (user_id is not None and user.id == UUID(str(user_id))) or (email is not None and user.email == email):
                return user
        raise UserNotFoundError(f"User with email: {email} or ID: {user_id} is not registered.")

    def _set_enabled(self, username: str, enabled: bool) -> None:
        user = self.get_user(email=username)
        self.users[user.id] = user.model_copy(update={"is_disabled": not enabled})

    def _fetch_enabled(self, username: str) -> bool:
        self.enabled_fetches += 1
        return not self.get_user(email=username).is_disabled

    def create_user(self, email: str, *, suppress_invite: bool = False) -> UUID:
        raise NotImplementedError

    def delete_user(self, username: str) -> None:
        raise NotImplementedError

    def reset_password(self, username: str) -> None:
        raise NotImplementedError

    def _fetch_mfa_enabled(self, username: str) -> bool:
        self.mfa_fetches += 1
        return username in self.mfa_enrolled

    def _reset_mfa(self, username: str) -> None:
        self.mfa_resets.append(username)
        self.mfa_enrolled.discard(username)

    def allowed_origins(self) -> list[str]:
        return []

    def set_password(self, email: str, password: str) -> None:
        raise NotImplementedError

    def describe_target(self) -> str:
        return "in-memory"


def _user(email: str, *, disabled: bool = False) -> CognitoUser:
    return CognitoUser(id=uuid4(), email=email, is_disabled=disabled)  # type: ignore[call-arg]


@pytest.fixture
def alice() -> CognitoUser:
    return _user("alice@example.com")


@pytest.fixture
def provider(alice) -> InMemoryProvider:
    return InMemoryProvider([alice, _user("bob@example.com", disabled=True)], mfa_enrolled={"alice@example.com"})


# --- get_username ------------------------------------------------------------------------


def test_get_username_returns_the_email_of_the_user_with_that_id(provider, alice):
    assert provider.get_username(alice.id) == "alice@example.com"


def test_get_username_surfaces_the_not_found_error(provider):
    with pytest.raises(UserNotFoundError):
        provider.get_username(uuid4())


# --- is_mfa_enabled cache ------------------------------------------------------------------


def test_mfa_state_positive_result_is_cached_within_the_ttl(provider):
    """verify_token asks on every request; an enrolled user must not cost a provider call each time."""
    assert provider.is_mfa_enabled("alice@example.com") is True
    assert provider.is_mfa_enabled("alice@example.com") is True
    assert provider.mfa_fetches == 1


def test_mfa_state_negative_result_is_never_cached(provider):
    """A user mid-enrolment must see their new state immediately, so negatives are re-fetched every time."""
    assert provider.is_mfa_enabled("bob@example.com") is False
    assert provider.is_mfa_enabled("bob@example.com") is False
    assert provider.mfa_fetches == 2


def test_mfa_state_cache_expires_after_the_ttl(provider):
    with patch("flip_api.auth.identity.base.time.monotonic", side_effect=[0.0, 0.0, 61.0, 61.0]):
        provider.is_mfa_enabled("alice@example.com")
        provider.is_mfa_enabled("alice@example.com")
    assert provider.mfa_fetches == 2


def test_reset_mfa_invalidates_the_cached_state(provider):
    """An admin reset must take effect on the very next request, not after the TTL."""
    assert provider.is_mfa_enabled("alice@example.com") is True
    provider.reset_mfa("alice@example.com")
    assert provider.mfa_resets == ["alice@example.com"]
    assert provider.is_mfa_enabled("alice@example.com") is False
    assert provider.mfa_fetches == 2


def test_reset_mfa_invalidates_the_state_cached_under_another_name_for_the_user(alice):
    """The gate asks under the token's username claim, the reset under the directory e-mail: they can differ."""
    token_username = str(alice.id)
    provider = InMemoryProvider([alice], mfa_enrolled={token_username, "alice@example.com"})
    assert provider.is_mfa_enabled(token_username) is True

    provider.reset_mfa("alice@example.com")
    provider.mfa_enrolled.discard(token_username)  # the backend holds one MFA state per user, whatever the name

    assert provider.is_mfa_enabled(token_username) is False


def test_mfa_cache_is_per_provider_instance(alice):
    """Two providers never share state, so a test double warmed in one cannot leak into another."""
    first = InMemoryProvider([alice], mfa_enrolled={"alice@example.com"})
    second = InMemoryProvider([alice], mfa_enrolled={"alice@example.com"})
    first.is_mfa_enabled("alice@example.com")
    second.is_mfa_enabled("alice@example.com")
    assert (first.mfa_fetches, second.mfa_fetches) == (1, 1)


# --- is_enabled cache ----------------------------------------------------------------------


def test_enabled_state_is_cached_within_the_ttl(provider):
    """Both token dependencies ask on every request; an enabled user must not cost a provider call each time."""
    assert provider.is_enabled("alice@example.com") is True
    assert provider.is_enabled("alice@example.com") is True
    assert provider.enabled_fetches == 1


def test_disabled_state_is_never_cached(provider):
    assert provider.is_enabled("bob@example.com") is False
    assert provider.is_enabled("bob@example.com") is False
    assert provider.enabled_fetches == 2


def test_enabled_state_cache_expires_after_the_ttl(provider):
    """A user disabled in another process, or at the provider itself, is refused here within the TTL."""
    with patch("flip_api.auth.identity.base.time.monotonic", side_effect=[0.0, 0.0, 61.0, 61.0]):
        provider.is_enabled("alice@example.com")
        provider.is_enabled("alice@example.com")
    assert provider.enabled_fetches == 2


def test_disabling_a_user_invalidates_their_cached_state(provider):
    """A disable must take effect on the user's very next request in this process, not after the TTL."""
    assert provider.is_enabled("alice@example.com") is True
    provider.set_enabled("alice@example.com", False)
    assert provider.is_enabled("alice@example.com") is False


def test_a_lookup_in_flight_during_a_disable_does_not_cache_its_stale_answer(provider):
    """The provider said yes, then an admin disabled the user before that answer was stored."""
    fetch = provider._fetch_enabled

    def fetch_then_be_disabled(username: str) -> bool:
        answer = fetch(username)
        provider.set_enabled(username, False)
        return answer

    with patch.object(provider, "_fetch_enabled", side_effect=fetch_then_be_disabled):
        assert provider.is_enabled("alice@example.com") is True  # the request already under way
    assert provider.is_enabled("alice@example.com") is False


def test_disabling_a_user_invalidates_the_state_cached_under_another_name_for_the_user(provider, alice):
    """The gate asks under the token's username claim, the admin route disables under the directory e-mail."""
    token_username = str(alice.id)
    by_email = provider._fetch_enabled
    with patch.object(provider, "_fetch_enabled", side_effect=lambda _name: by_email("alice@example.com")):
        assert provider.is_enabled(token_username) is True
        provider.set_enabled("alice@example.com", False)
        assert provider.is_enabled(token_username) is False


def test_a_lookup_landing_while_the_disable_is_in_flight_is_not_left_cached(provider):
    apply = provider._set_enabled

    def a_request_lands_first(username: str, enabled: bool) -> None:
        assert provider.is_enabled(username) is True
        apply(username, enabled)

    with patch.object(provider, "_set_enabled", side_effect=a_request_lands_first):
        provider.set_enabled("alice@example.com", False)
    assert provider.is_enabled("alice@example.com") is False


def test_a_disable_that_raised_after_landing_still_invalidates_the_cached_state(provider):
    """A timeout can follow a change the backend did apply; the admin sees an error, the user must not stay in."""
    apply = provider._set_enabled

    def land_then_time_out(username: str, enabled: bool) -> None:
        apply(username, enabled)
        raise TimeoutError

    assert provider.is_enabled("alice@example.com") is True
    with patch.object(provider, "_set_enabled", side_effect=land_then_time_out), pytest.raises(TimeoutError):
        provider.set_enabled("alice@example.com", False)
    assert provider.is_enabled("alice@example.com") is False


def test_an_mfa_reset_that_raised_after_landing_still_invalidates_the_cached_state(provider):
    reset = provider._reset_mfa

    def land_then_time_out(username: str) -> None:
        reset(username)
        raise TimeoutError

    assert provider.is_mfa_enabled("alice@example.com") is True
    with patch.object(provider, "_reset_mfa", side_effect=land_then_time_out), pytest.raises(TimeoutError):
        provider.reset_mfa("alice@example.com")
    assert provider.is_mfa_enabled("alice@example.com") is False


def test_enabled_and_mfa_states_are_cached_apart(provider):
    """One answer must never be served for the other question."""
    provider.mfa_enrolled.add("bob@example.com")
    assert provider.is_mfa_enabled("bob@example.com") is True
    assert provider.is_enabled("bob@example.com") is False


# --- filter_enabled_users ----------------------------------------------------------------


def test_filter_enabled_users_keeps_only_known_enabled_ids(provider, alice):
    disabled_bob = next(u for u in provider.users.values() if u.email == "bob@example.com")
    unknown = uuid4()
    with patch("flip_api.auth.identity.base.logger") as logger:
        assert provider.filter_enabled_users([alice.id, disabled_bob.id, unknown]) == [alice.id]
    assert logger.warning.call_count == 2


def test_filter_enabled_users_short_circuits_on_an_empty_list(provider):
    with patch.object(provider, "list_users") as list_users:
        assert provider.filter_enabled_users([]) == []
    list_users.assert_not_called()
