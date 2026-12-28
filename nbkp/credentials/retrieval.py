"""
Retrieving secrets from the configured credential provider.

Keyring, prompt, environment variable or command, cached for one run and
prefetched before a run that would otherwise prompt midway.
"""

import os
import shlex
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum, auto
from pathlib import Path
from types import MappingProxyType

from pydantic import SecretStr

from nbkp.config import (
    Config,
    CredentialId,
    CredentialProvider,
    SecretFallback,
    SyncSlug,
    VolumeSlug,
    passphrase_env_var,
)


class CredentialErrorKind(StrEnum):
    """Why a secret could not be retrieved from its provider."""

    NOT_INSTALLED = auto()
    NOT_FOUND = auto()
    BACKEND_UNAVAILABLE = auto()
    ENV_UNSET = auto()
    COMMAND_MISSING = auto()
    COMMAND_FAILED = auto()
    COMMAND_NOT_RUNNABLE = auto()
    EMPTY = auto()


class CredentialError(Exception):
    """
    A secret could not be retrieved; *kind* says why.

    The fields that apply to *kind* are set: *credential_id* for the keyring,
    *env_var* for the environment, *command* (and *exit_code*) for a credential
    command, *detail* for the underlying error or the command's stderr, and
    *provider* and *credential_id* for an empty secret. *fallback* is where the secret
    could have been instead. The message users see is rendered by
    ``nbkp.credentials.output`` from these fields.
    """

    def __init__(
        self,
        kind: CredentialErrorKind,
        *,
        credential_id: CredentialId | None = None,
        env_var: str | None = None,
        command: list[str] | None = None,
        exit_code: int | None = None,
        detail: str | None = None,
        provider: CredentialProvider | None = None,
        fallback: SecretFallback | None = None,
    ) -> None:
        """Build the error from its kind and the fields that apply to it."""
        self.kind = kind
        self.credential_id = credential_id
        self.env_var = env_var
        self.command = command
        self.exit_code = exit_code
        self.detail = detail
        self.provider = provider
        self.fallback = fallback
        super().__init__(
            ": ".join(
                str(part)
                for part in (kind, credential_id, env_var, provider, exit_code, detail)
                if part is not None
            ),
        )


class PromptNotSuppliedError(ValueError):
    """
    A ``prompt``-provider secret was retrieved without a prompt function.

    A wiring bug, not a user error: every caller that can retrieve such a
    secret must pass the CLI prompt.
    """

    def __init__(self) -> None:
        """Build the error; its message names the missing prompt function."""
        super().__init__(
            "credential-provider 'prompt' needs a prompt function; none was supplied",
        )


def _from_keyring(credential_id: CredentialId) -> str:
    try:
        import keyring  # noqa: PLC0415 -- optional extra (nbkp[keyring])
        from keyring.errors import KeyringError  # noqa: PLC0415 -- optional extra
    except ImportError:
        raise CredentialError(CredentialErrorKind.NOT_INSTALLED) from None

    try:
        password = keyring.get_password("nbkp", credential_id)
    except KeyringError as e:
        # No usable backend (headless host, timer session) or a locked
        # store: a retrieval failure like any other, so prefetch reports it
        # as a warning and unlock as PASSPHRASE_NOT_AVAILABLE.
        raise CredentialError(
            CredentialErrorKind.BACKEND_UNAVAILABLE,
            credential_id=credential_id,
            detail=str(e),
        ) from e
    if password is None:
        raise CredentialError(
            CredentialErrorKind.NOT_FOUND,
            credential_id=credential_id,
        )
    return password


type CredentialFn = Callable[[CredentialId], str]
"""Returns the secret of a credential id, raising :class:`CredentialError`."""


class CredentialFnNotSuppliedError(RuntimeError):
    """
    A sync with credentials was run without a way to retrieve them.

    A wiring bug, not a user error: a mount session has the function to pass.
    """

    def __init__(self, credential_id: CredentialId) -> None:
        """Build the error; its message names the credential."""
        super().__init__(f"no credential function to retrieve '{credential_id}' with")


def no_credential_fn(credential_id: CredentialId) -> str:
    """Refuse to retrieve anything: the default where no sync should need it."""
    raise CredentialFnNotSuppliedError(credential_id)


type PromptFn = Callable[[CredentialId], str]
"""Asks the operator for the secret of a credential id (``prompt`` provider).

Supplied by the CLI layer, so this package stays free of terminal I/O.
"""


def _from_prompt(credential_id: CredentialId, prompt: PromptFn | None) -> str:
    if prompt is None:
        raise PromptNotSuppliedError
    return prompt(credential_id)


def _from_env(credential_id: CredentialId, environ: Mapping[str, str]) -> str:
    env_var = passphrase_env_var(credential_id)
    value = environ.get(env_var)
    if value is None:
        raise CredentialError(CredentialErrorKind.ENV_UNSET, env_var=env_var)
    return value


type CommandFn = Callable[[list[str]], subprocess.CompletedProcess[str]]
"""Runs the ``command`` provider's command, capturing its output as text."""


def run_captured(command: list[str]) -> subprocess.CompletedProcess[str]:
    """
    Run *command* and return its result, stdout and stderr captured as text.

    A non-zero exit is returned, not raised; a command that cannot be started
    raises ``OSError``.
    """
    return subprocess.run(command, capture_output=True, text=True, check=False)


def _from_command(
    credential_id: CredentialId,
    command_template: list[str] | None,
    run: CommandFn,
) -> str:
    if command_template is None:
        raise CredentialError(CredentialErrorKind.COMMAND_MISSING)
    program, *args = (arg.replace("{id}", credential_id) for arg in command_template)
    # No shell runs the command, so nothing else expands a `~/bin/get-pass` the
    # user wrote. Only the program is a path for certain; the arguments may be
    # anything, a `~` inside a vault reference included.
    command = [str(Path(program).expanduser()), *args]
    try:
        result = run(command)
    except OSError as e:
        # Left uncaught, this would crash prefetch, or reach unlock as an
        # OSError and be mislabelled an unreachable host.
        raise CredentialError(
            CredentialErrorKind.COMMAND_NOT_RUNNABLE,
            command=command,
            detail=str(e),
        ) from e
    if result.returncode != 0:
        raise CredentialError(
            CredentialErrorKind.COMMAND_FAILED,
            command=command,
            exit_code=result.returncode,
            detail=result.stderr.strip(),
        )
    return _first_line(result.stdout)


def _first_line(output: str) -> str:
    """
    Return the secret in a command's output.

    Its first line, as ``pass`` stores it (later lines hold metadata), without the line
    break but with any surrounding spaces, which may belong to the secret.
    """
    return output.partition("\n")[0].removesuffix("\r")


@dataclass(frozen=True)
class FoundSecret:
    """A secret that did not come from the provider."""

    source: str
    """Where it was: the name of a variable, or a command."""
    secret: SecretStr


def find_fallback(
    fallback: SecretFallback,
    environ: Mapping[str, str],
    run: CommandFn,
) -> FoundSecret | None:
    """
    Return the first secret that *fallback* has, an empty one counting as none.

    A command that is not installed or that fails has none: nobody asked for it, so it
    is not an error of its own.
    """
    variable = next((v for v in fallback.variables if environ.get(v, "") != ""), None)
    if variable is not None:
        return FoundSecret(variable, SecretStr(environ[variable]))
    try:
        result = run(list(fallback.command))
    except OSError:
        return None
    secret = _first_line(result.stdout) if result.returncode == 0 else ""
    return (
        FoundSecret(shlex.join(fallback.command), SecretStr(secret)) if secret else None
    )


def retrieve_credential(
    credential_id: CredentialId,
    provider: CredentialProvider,
    command_template: list[str] | None = None,
    environ: Mapping[str, str] = os.environ,
    prompt: PromptFn | None = None,
    *,
    run: CommandFn = run_captured,
) -> str:
    """
    Retrieve a secret from its configured provider; an empty one is an error.

    ``environ`` is where the ``env`` provider looks the secret up; ``prompt`` is how
    the ``prompt`` provider asks for it; ``run`` is how the ``command`` provider runs
    its command.
    """
    match provider:
        case CredentialProvider.KEYRING:
            secret = _from_keyring(credential_id)
        case CredentialProvider.PROMPT:
            secret = _from_prompt(credential_id, prompt)
        case CredentialProvider.ENV:
            secret = _from_env(credential_id, environ)
        case CredentialProvider.COMMAND:
            secret = _from_command(credential_id, command_template, run)
    if not secret:
        # An empty variable or a command printing nothing: no LUKS key is empty, and
        # unlock would only fail with udisks' generic error, not naming the provider.
        raise CredentialError(
            CredentialErrorKind.EMPTY,
            credential_id=credential_id,
            provider=provider,
        )
    return secret


class CredentialCache:
    """
    In-memory cache for secrets during a single run.

    Values are stored as ``SecretStr`` to prevent accidental logging.
    """

    def __init__(self) -> None:
        """Build an empty cache."""
        self._cache: dict[CredentialId, SecretStr] = {}

    def get_or_retrieve(
        self,
        credential_id: CredentialId,
        retrieve_fn: CredentialFn,
    ) -> str:
        """
        Return the secret of *credential_id*, retrieving it on first use.

        *retrieve_fn* is called only on a miss; an exception it raises propagates
        and nothing is cached, so the next call retries.
        """
        if credential_id not in self._cache:
            self._cache[credential_id] = SecretStr(retrieve_fn(credential_id))
        return self._cache[credential_id].get_secret_value()

    def clear(self) -> None:
        """Forget every cached secret, so none outlives the run."""
        self._cache.clear()


def build_credential_fn(
    provider: CredentialProvider,
    command_template: list[str] | None,
    *,
    prompt: PromptFn,
    environ: Mapping[str, str] = os.environ,
    run: CommandFn = run_captured,
    fallbacks: Mapping[CredentialId, SecretFallback] = MappingProxyType({}),
) -> tuple[CredentialFn, CredentialCache]:
    """
    Build a secret retrieval function backed by a per-run cache.

    *prompt*, *environ* and *run* are handed to :func:`retrieve_credential`:
    each is used only by its own provider. *fallbacks* are where to look, with *environ*
    and *run* too, when the provider has no secret for an id, by id
    (:meth:`~nbkp.config.Config.secret_fallbacks`).
    """
    cache = CredentialCache()

    def retrieve(credential_id: CredentialId) -> str:
        try:
            return retrieve_credential(
                credential_id,
                provider,
                command_template,
                environ,
                prompt,
                run=run,
            )
        except CredentialError as e:
            e.fallback = fallbacks.get(credential_id)
            found = find_fallback(e.fallback, environ, run) if e.fallback else None
            if found is None:
                raise
            return found.secret.get_secret_value()

    def credential_fn(credential_id: CredentialId) -> str:
        return cache.get_or_retrieve(credential_id, retrieve)

    return credential_fn, cache


@dataclass(frozen=True)
class CredentialUses:
    """What needs a credential, by slug and in the config's order."""

    volumes: tuple[VolumeSlug, ...] = ()
    """The volumes it unlocks."""
    syncs: tuple[SyncSlug, ...] = ()
    """The syncs whose command gets it."""


def collect_credential_uses(config: Config) -> dict[CredentialId, CredentialUses]:
    """
    Map each configured credential id to what uses it.

    Covers *every* encrypted mount-managed volume, whether or not its drive is
    currently plugged in, and every enabled sync.
    """
    volumes = [
        (passphrase_id, vol.slug)
        for vol in config.volumes.values()
        if vol.mount is not None
        for passphrase_id in vol.mount.unlock_passphrase_ids
    ]
    syncs = [
        (credential_id, sync.slug)
        for sync in config.syncs.values()
        if sync.enabled
        for credential_id in config.credential_ids_of(sync)
    ]
    return {
        credential_id: CredentialUses(
            volumes=tuple(slug for used, slug in volumes if used == credential_id),
            syncs=tuple(slug for used, slug in syncs if used == credential_id),
        )
        for credential_id in dict.fromkeys(used for used, _ in [*volumes, *syncs])
    }


# Providers worth retrieving eagerly.  ``prompt`` is deliberately excluded:
# prefetching it would ask the operator to type the passphrase of every
# encrypted volume, including drives that are not plugged in — the opposite
# of the unattended-run goal that prefetching serves.
_PREFETCHABLE_PROVIDERS: frozenset[CredentialProvider] = frozenset(
    {
        CredentialProvider.KEYRING,
        CredentialProvider.ENV,
        CredentialProvider.COMMAND,
    },
)


def is_prefetchable(provider: CredentialProvider) -> bool:
    """Whether :func:`prefetch_credentials` retrieves anything from ``provider``."""
    return provider in _PREFETCHABLE_PROVIDERS


@dataclass(frozen=True)
class CredentialPrefetch:
    """
    The outcome of prefetching one credential, and what uses it.

    On failure, *error* says why it could not be retrieved.
    """

    credential_id: CredentialId
    uses: CredentialUses
    success: bool
    error: CredentialError | None = None
    source: str | None = None
    """The variable or the command that has it, when the provider does not."""


def prefetch_credentials(
    config: Config,
    credential_fn: CredentialFn,
    *,
    on_prefetch_start: Callable[[CredentialId], None] | None = None,
    on_prefetch_end: Callable[[CredentialId, CredentialPrefetch], None] | None = None,
) -> list[CredentialPrefetch]:
    """
    Warm the cache with *every* configured credential.

    Called once before the mount phase so that all credential-store access
    happens up front, in a single burst.  OS secret stores (macOS Keychain,
    Linux SecretService) gate access per *item* and per *binary*, so a run
    that only reads the passphrases of the drives currently plugged in leaves
    the remaining items un-approved — and the next run with a different drive
    attached blocks on an interactive approval dialog.  Reading them all,
    including the ones this run has no use for, means one approval pass covers
    every drive and subsequent runs are unattended.

    Retrieval is **best-effort**: a credential that cannot be retrieved is
    reported and skipped rather than aborting.  A missing one only matters for a
    drive that is actually present, or a sync that could run, and surfaces with
    the same error at unlock time or in preflight.  Failures are not cached, so
    both retry retrieval.

    Returns one :class:`CredentialPrefetch` per configured credential, in id
    order.  Returns an empty list when the provider is not prefetchable (see
    ``_PREFETCHABLE_PROVIDERS``) or nothing needs a credential.
    """
    if not is_prefetchable(config.credential_provider):
        return []

    uses = collect_credential_uses(config)
    return [
        _prefetch_one(
            credential_id,
            uses[credential_id],
            credential_fn,
            on_prefetch_start,
            on_prefetch_end,
        )
        for credential_id in sorted(uses)
    ]


def _prefetch_one(
    credential_id: CredentialId,
    uses: CredentialUses,
    credential_fn: CredentialFn,
    on_prefetch_start: Callable[[CredentialId], None] | None,
    on_prefetch_end: Callable[[CredentialId, CredentialPrefetch], None] | None,
) -> CredentialPrefetch:
    if on_prefetch_start is not None:
        on_prefetch_start(credential_id)
    try:
        credential_fn(credential_id)
        result = CredentialPrefetch(credential_id, uses, success=True)
    except CredentialError as e:
        result = CredentialPrefetch(
            credential_id,
            uses,
            success=False,
            error=e,
        )
    if on_prefetch_end is not None:
        on_prefetch_end(credential_id, result)
    return result


def apply_fallback(
    result: CredentialPrefetch,
    fallback: SecretFallback | None,
    environ: Mapping[str, str],
    run: CommandFn,
) -> CredentialPrefetch:
    """
    Return *result* as a run sees it, which also looks in *fallback*.

    That is what :func:`build_credential_fn` does, but this says which one it was.
    """
    if result.error is None or fallback is None:
        return result
    found = find_fallback(fallback, environ, run)
    if found is not None:
        return replace(result, success=True, error=None, source=found.source)
    result.error.fallback = fallback
    return result


def prefetch_count(config: Config) -> int:
    """Count the credentials :func:`prefetch_credentials` would retrieve."""
    return (
        len(collect_credential_uses(config))
        if is_prefetchable(config.credential_provider)
        else 0
    )
