"""Integration test: a secret comes from a real system keyring."""

from collections.abc import Generator

import keyring
import pytest
from keyring.backends import SecretService
from pydantic import SecretStr

from nbkp.config import CredentialId, CredentialProvider
from nbkp.credentials import (
    CredentialError,
    CredentialErrorKind,
    retrieve_credential,
)
from tests._runtimes import Capability
from tests._runtimes.wsl2.keyring import unlock_keyring

pytestmark = pytest.mark.needs(Capability.KEYRING)

_ID = CredentialId("nbkp-test")


@pytest.fixture
def system_keyring() -> Generator[None]:
    """Use the system's keyring, in place of the one that always fails."""
    isolated = keyring.get_keyring()
    unlock_keyring()
    keyring.set_keyring(SecretService.Keyring())
    try:
        yield
    finally:
        keyring.set_keyring(isolated)


@pytest.mark.usefixtures("system_keyring")
def test_a_stored_secret_is_retrieved() -> None:
    keyring.set_password("nbkp", _ID, "s3cret")
    try:
        assert retrieve_credential(_ID, CredentialProvider.KEYRING) == SecretStr(
            "s3cret",
        )
    finally:
        keyring.delete_password("nbkp", _ID)


@pytest.mark.usefixtures("system_keyring")
def test_a_missing_secret_is_not_found() -> None:
    with pytest.raises(CredentialError) as error:
        retrieve_credential(_ID, CredentialProvider.KEYRING)
    assert error.value.kind == CredentialErrorKind.NOT_FOUND
