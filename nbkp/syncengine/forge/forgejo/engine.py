"""What is particular to Forgejo, beside its API."""

from collections.abc import Sequence
from typing import override

from pydantic import SecretStr

from nbkp.syncengine.forge.engine import ForgeEngine, ForgeRepository
lazy from nbkp.syncengine.forge.forgejo.api import check_access, list_repositories


class ForgejoEngine(ForgeEngine):
    """Reads from a Forgejo server, such as Codeberg."""

    @property
    @override
    def username(self) -> str:
        # Forgejo accepts any name with a token.
        return "x-access-token"

    @override
    def check_access(self, url: str, token: SecretStr | None) -> None:
        check_access(url, token)

    @override
    def list_repositories(
        self,
        url: str,
        token: SecretStr | None,
        owners: Sequence[str],
    ) -> list[ForgeRepository]:
        return list_repositories(url, token, owners)

    @override
    def new_token_url(self, url: str, *, reads_code: bool) -> str:
        # The page takes nothing from its address. What lists repositories reads their
        # code too: Forgejo has one scope for both.
        return f"{url}/user/settings/applications"
