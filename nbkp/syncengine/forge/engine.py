"""What nbkp asks of a forge, whichever one it is."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import SecretStr

from nbkp.syncengine.service import ServiceState


class ForgeApiError(Exception):
    """A forge did not answer, or refused; *detail* says which, in its words."""

    def __init__(self, state: ServiceState, detail: str) -> None:
        """Build the error from what happened."""
        self.state = state
        self.detail = detail
        super().__init__(detail)


@dataclass(frozen=True)
class ForgeRepository:
    """A repository as the listing gives it."""

    full_name: str
    """``<owner>/<name>``, spelled as the forge does."""
    fork: bool | None
    """``None`` when the forge does not tell, which it may not without a token."""
    may_have_wiki: bool
    """Whether its wiki is turned on. Most forges do not tell whether it has a page."""


class ForgeEngine(Protocol):
    """
    How to read from one kind of forge.

    Each method takes the *url* of the server, without a path.
    """

    @property
    def username(self) -> str:
        """Return the name that goes with a token, for git over HTTPS."""
        ...

    def check_access(self, url: str, token: SecretStr | None) -> None:
        """
        Ask the forge for something that *token* opens, or without one, anything.

        Does not retry. Raises :class:`ForgeApiError` when it does not answer, or
        refuses *token*.
        """
        ...

    def list_repositories(
        self,
        url: str,
        token: SecretStr | None,
        owners: Sequence[str],
    ) -> list[ForgeRepository]:
        """
        Return the repositories of *owners* that *token* can see, sorted by name.

        Without *owners*, those of the account *token* belongs to. Raises
        :class:`ForgeApiError`.
        """
        ...

    def new_token_url(self, url: str, *, reads_code: bool) -> str:
        """
        Return the page that creates a token.

        Where the forge allows it, the form is filled in with no more than needed: to
        list repositories, and with *reads_code*, to clone them too.
        """
        ...
