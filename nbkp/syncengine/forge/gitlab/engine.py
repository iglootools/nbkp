"""What is particular to GitLab, beside its API."""

from collections.abc import Sequence
from typing import override
from urllib.parse import urlencode

from pydantic import SecretStr

from nbkp.syncengine.forge.engine import ForgeEngine, ForgeRepository
lazy from nbkp.syncengine.forge.gitlab.api import check_access, list_repositories


class GitlabEngine(ForgeEngine):
    """Reads from gitlab.com, or from a GitLab server of one's own."""

    @property
    @override
    def username(self) -> str:
        # GitLab accepts any name with a token.
        return "oauth2"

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
        scopes = ["read_api", *(["read_repository"] if reads_code else [])]
        query = urlencode({"name": "nbkp", "scopes": ",".join(scopes)}, safe=",")
        return f"{url}/-/user_settings/personal_access_tokens?{query}"
