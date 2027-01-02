"""The config model of a git sync, and where the mirror of a repository goes."""

import re
from dataclasses import dataclass
from itertools import groupby
from typing import Annotated, ClassVar, Literal, override

from pydantic import AfterValidator, Field, model_validator

from nbkp.config.protocol.credentials import CredentialId
from nbkp.config.protocol.ends import GitServer
from nbkp.config.protocol.errors import ConfigValidationErrorKind, config_error
from nbkp.config.protocol.routes import Route, Unserviced
from nbkp.config.protocol.slugs import SyncEndpointSlug
from nbkp.config.protocol.sync_base import HostSyncConfig

_URL = re.compile(
    r"(?P<scheme>https?|ssh|git)://"
    r"(?:(?P<user>[^/@:]+)(?P<password>:[^/@]*)?@)?"
    r"(?P<host>[^/@:]*)(?P<port>:\d+)?/(?P<path>.+)",
)
# git reads it as ssh when no slash comes before the first colon. Two colons in a row
# would name a program to run instead.
_SCP_LIKE = re.compile(r"(?:[^/@:\s]+@)?(?P<host>[^/@:\s-][^/@:\s]*):(?P<path>[^:].*)")
# What git takes for a directory: without a colon, anything is one.
_LOCAL = re.compile(r"file://.*|[/.~].*|[^-:][^:]*")


@dataclass(frozen=True)
class GitUrl:
    """What nbkp needs to know of a repository's URL."""

    scheme: str
    host: str
    """Without the port."""
    origin: str
    """The server, as a URL: what a password may be sent to."""
    mirror_path: str
    """Where its mirror goes below the destination: ``<host>/<path>.git``."""


def parse_git_url(url: str) -> GitUrl:
    """
    Return the parts of *url*, which may also be ``host:path``.

    Raises an ``invalid-git-url``, ``git-local-path`` or ``git-url-with-password``
    error.
    """
    if _LOCAL.fullmatch(url) and url.isprintable():
        # A source endpoint makes its volume a part of the backup graph.
        raise config_error(ConfigValidationErrorKind.GIT_LOCAL_PATH, url=url)
    if match := _URL.fullmatch(url):
        if match["password"] is not None:
            # Not repeated in the message: it holds the password.
            raise config_error(
                ConfigValidationErrorKind.GIT_URL_WITH_PASSWORD,
                host=match["host"],
            )
        scheme, host, path = match["scheme"], match["host"].lower(), match["path"]
        origin = f"{scheme}://{host}{match['port'] or ''}"
        valid = bool(host)
    elif "://" not in url and (match := _SCP_LIKE.fullmatch(url)):
        scheme, host, path = "ssh", match["host"].lower(), match["path"]
        origin, valid = f"ssh://{host}", True
    else:
        scheme, host, path, origin, valid = "", "", "", "", False
    segments = [
        *([host] if host else []),
        *(part for part in path.removesuffix("/").split("/") if part),
    ]
    # A mirror path that leaves the destination, or that names a directory git and
    # nbkp give another meaning, would write somewhere else.
    unsafe = {".", "..", ".git"} & {*segments}
    if not valid or unsafe or not path.strip("/") or not url.isprintable():
        raise config_error(ConfigValidationErrorKind.INVALID_GIT_URL, url=url)
    return GitUrl(
        scheme=scheme,
        host=host,
        origin=origin,
        mirror_path=f"{'/'.join(segments).removesuffix('.git')}.git",
    )


def _check_git_url(url: str) -> str:
    parse_git_url(url)
    return url


class GitSyncConfig(HostSyncConfig):
    """
    A sync that mirrors git repositories: every branch, tag and other ref.

    It takes a list of URLs, or every repository below a source endpoint.
    """

    routes: ClassVar = (
        Route(
            (Unserviced.SYNC_ENDPOINT, Unserviced.NOTHING),
            (Unserviced.SYNC_ENDPOINT,),
        ),
    )

    type: Literal["git"] = Field(
        default="git",
        description="What moves the data: git",
    )
    source: SyncEndpointSlug | None = Field(
        default=None,
        min_length=1,
        description=(
            "Sync endpoint whose repositories are mirrored, wherever they are below it."
            " Give this or `repositories`"
        ),
    )
    repositories: list[Annotated[str, AfterValidator(_check_git_url)]] = Field(
        default_factory=list,
        description=(
            "URLs of the repositories to mirror, such as"
            " `https://github.com/iglootools/nbkp.git` or"
            " `git@example.com:notes.git`. For those on a volume of the host that runs"
            " the sync, give `source` instead"
        ),
    )
    exclude: list[Annotated[str, Field(pattern=r"[^/]")]] = Field(
        default_factory=list,
        description=(
            "Folders below `source` to leave out, with every repository in them, as"
            ' patterns such as `["vendor", "*-archive", "work/old"]`'
        ),
    )
    destination: SyncEndpointSlug = Field(
        ...,
        min_length=1,
        description="Sync endpoint the mirrors go into, as bare repositories",
    )
    lfs: bool = Field(
        default=True,
        description=(
            "Whether to also fetch the files that Git LFS keeps out of a repository."
            " Only a repository that uses it needs `git-lfs`"
        ),
    )
    credential_id: CredentialId | None = Field(
        default=None,
        min_length=1,
        description=(
            "Id that the password or token for the server has in the"
            " `credential-provider`. Only for `https://` repositories, all on one"
            " server. Without it, git uses your own setup: a credential helper, or an"
            " SSH key"
        ),
    )
    username: str = Field(
        default="git",
        pattern=r"^[^\s:/@]+$",
        description=(
            "User name sent with the credential. Most servers accept any with a token"
        ),
    )

    @property
    def urls(self) -> list[GitUrl]:
        """Return the parsed ``repositories``."""
        return [parse_git_url(url) for url in self.repositories]

    @property
    @override
    def unnamed_sources(self) -> tuple[GitServer, ...]:
        # The same server over https and ssh is one.
        hosts = dict.fromkeys(url.host for url in self.urls)
        return tuple(GitServer(host) for host in hosts)

    @property
    @override
    def credential_ids(self) -> tuple[CredentialId, ...]:
        return (self.credential_id,) if self.credential_id is not None else ()

    @model_validator(mode="after")
    def validate_repositories(self) -> GitSyncConfig:
        """Check that the sync says what to mirror, and each mirror has its place."""
        if (self.source is None) == (not self.repositories):
            raise config_error(ConfigValidationErrorKind.GIT_WHAT_TO_MIRROR)
        if self.exclude and self.source is None:
            raise config_error(ConfigValidationErrorKind.GIT_EXCLUDE_WITHOUT_SOURCE)
        # Compared without case, as some filesystems do.
        paths = sorted(url.mirror_path.casefold() for url in self.urls)
        shared = [path for path, same in groupby(paths) if len([*same]) > 1]
        if shared:
            raise config_error(
                ConfigValidationErrorKind.GIT_SHARED_MIRROR,
                paths=shared,
            )
        # The password must not reach a server it is not for, nor travel in clear.
        origins = {url.origin for url in self.urls}
        if self.credential_id is not None and (
            len(origins) != 1 or not next(iter(origins)).startswith("https://")
        ):
            raise config_error(ConfigValidationErrorKind.GIT_CREDENTIAL_SERVER)
        return self
