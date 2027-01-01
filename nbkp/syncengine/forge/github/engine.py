"""What is particular to GitHub, beside its API."""

from collections.abc import Sequence
from typing import override
from urllib.parse import urlencode

from pydantic import SecretStr

from nbkp.syncengine.forge.engine import ForgeEngine, ForgeRepository
lazy from nbkp.syncengine.forge.github.api import check_access, list_repositories


class GithubEngine(ForgeEngine):
    """Reads from github.com, or from a GitHub Enterprise Server."""

    @property
    @override
    def username(self) -> str:
        # What GitHub documents for a token. It accepts any name.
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
        permissions = {
            "metadata": "read",
            **({"contents": "read"} if reads_code else {}),
        }
        query = urlencode({"name": "nbkp", **permissions})
        return f"{url}/settings/personal-access-tokens/new?{query}"
