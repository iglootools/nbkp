import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import override

import keyring
import pytest
from keyring import errors as keyring_errors
from keyring.backend import KeyringBackend
from pydantic import SecretStr
from pytest import MonkeyPatch  # noqa: PT013, TID251 -- (b) the keyring extra, simulated as missing

from nbkp.config import (
    CommandSyncConfig,
    Config,
    CredentialId,
    CredentialProvider,
    LocalVolume,
    LuksEncryptionConfig,
    SyncEndpoint,
    SyncSlug,
    UdisksMountConfig,
    Volume,
    VolumeSlug,
    passphrase_env_var,
)
from nbkp.credentials import (
    CommandFn,
    CredentialCache,
    CredentialError,
    CredentialErrorKind,
    CredentialUses,
    PromptNotSuppliedError,
    collect_credential_uses,
    prefetch_count,
    prefetch_credentials,
    retrieve_credential,
)


class _StoreKeyring(KeyringBackend):
    """A keyring backend over a dict, or failing with *error* when given."""

    # keyring types priority as a read-only class property, yet its own
    # backends, and its documentation, override it with a plain number.
    priority = 1  # noqa: DC06 -- keyring reads it

    def __init__(
        self,
        passwords: dict[tuple[str, str], str] | None = None,
        error: Exception | None = None,
    ) -> None:
        super().__init__()
        self._passwords = passwords or {}
        self._error = error

    @override
    def get_password(self, service: str, username: str) -> str | None:
        if self._error is not None:
            raise self._error
        return self._passwords.get((service, username))

    @override
    def set_password(  # noqa: DC04 -- abstract in KeyringBackend
        self,
        service: str,
        username: str,
        password: str,
    ) -> None:
        self._passwords[(service, username)] = password


@pytest.fixture
def use_keyring() -> Iterator[Callable[[KeyringBackend], None]]:
    """
    Install a keyring backend for one test, through keyring's own API.

    The backend is process-wide state: conftest points it at the fail
    backend for the session, and this restores that afterwards.
    """
    previous = keyring.get_keyring()
    yield keyring.set_keyring
    keyring.set_keyring(previous)


class TestRetrieveCredentialKeyring:
    def test_returns_password_from_keyring(
        self,
        use_keyring: Callable[[KeyringBackend], None],
    ) -> None:
        use_keyring(_StoreKeyring({("nbkp", "disk1"): "secret123"}))
        result = retrieve_credential(CredentialId("disk1"), CredentialProvider.KEYRING)
        assert result == SecretStr("secret123")

    def test_raises_when_password_not_found(
        self,
        use_keyring: Callable[[KeyringBackend], None],
    ) -> None:
        use_keyring(_StoreKeyring({("nbkp", "other"): "secret123"}))
        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(CredentialId("disk1"), CredentialProvider.KEYRING)
        assert excinfo.value.kind == CredentialErrorKind.NOT_FOUND

    @pytest.mark.parametrize(
        "backend_error",
        [
            keyring_errors.NoKeyringError("no backend"),
            keyring_errors.KeyringLocked("x"),
        ],
    )
    def test_backend_error_becomes_credential_error(
        self,
        backend_error: Exception,
        use_keyring: Callable[[KeyringBackend], None],
    ) -> None:
        use_keyring(_StoreKeyring(error=backend_error))
        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(CredentialId("disk1"), CredentialProvider.KEYRING)
        assert excinfo.value.kind == CredentialErrorKind.BACKEND_UNAVAILABLE

    def test_raises_when_keyring_not_installed(self) -> None:
        # The test environment installs every extra, so the missing one is
        # simulated: a None entry makes `import keyring` raise ImportError.
        with MonkeyPatch.context() as patch:
            patch.setitem(sys.modules, "keyring", None)
            with pytest.raises(CredentialError) as excinfo:
                retrieve_credential(CredentialId("disk1"), CredentialProvider.KEYRING)
        assert excinfo.value.kind == CredentialErrorKind.NOT_INSTALLED


class TestRetrieveCredentialPrompt:
    def test_returns_prompted_value(self) -> None:
        asked: list[str] = []

        def prompt(credential_id: str) -> SecretStr:
            asked.append(credential_id)
            return SecretStr("typed-secret")

        result = retrieve_credential(
            CredentialId("disk1"),
            CredentialProvider.PROMPT,
            prompt=prompt,
        )
        assert result == SecretStr("typed-secret")
        assert asked == ["disk1"]

    def test_missing_prompt_function_raises(self) -> None:
        with pytest.raises(PromptNotSuppliedError):
            retrieve_credential(CredentialId("disk1"), CredentialProvider.PROMPT)


class TestRetrieveCredentialEnv:
    def test_returns_env_value(self) -> None:
        result = retrieve_credential(
            CredentialId("disk1"),
            CredentialProvider.ENV,
            environ={"NBKP_PASSPHRASE_DISK1": "env-secret"},
        )
        assert result == SecretStr("env-secret")

    def test_converts_hyphens_to_underscores(self) -> None:
        result = retrieve_credential(
            CredentialId("my-disk"),
            CredentialProvider.ENV,
            environ={"NBKP_PASSPHRASE_MY_DISK": "env-secret"},
        )
        assert result == SecretStr("env-secret")

    def test_maps_every_non_alphanumeric_to_underscore(self) -> None:
        assert (
            passphrase_env_var(CredentialId("nas.disk-1"))
            == "NBKP_PASSPHRASE_NAS_DISK_1"
        )

    def test_raises_when_env_not_set(self) -> None:
        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(
                CredentialId("disk1"),
                CredentialProvider.ENV,
                environ={},
            )
        assert excinfo.value.kind == CredentialErrorKind.ENV_UNSET
        assert excinfo.value.env_var == passphrase_env_var(CredentialId("disk1"))


def _command_runner(
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> tuple[list[list[str]], CommandFn]:
    """Return a CommandFn answering every command alike, and the commands it ran."""
    ran: list[list[str]] = []

    def run(command: list[str]) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    return ran, run


class TestRetrieveCredentialCommand:
    def test_returns_command_output(self) -> None:
        ran, run = _command_runner(stdout="cmd-secret\n")

        result = retrieve_credential(
            CredentialId("disk1"),
            CredentialProvider.COMMAND,
            command_template=["pass", "show", "nbkp/{id}"],
            run=run,
        )

        assert result == SecretStr("cmd-secret")
        assert ran == [["pass", "show", "nbkp/disk1"]]

    def test_replaces_id_in_template(self) -> None:
        ran, run = _command_runner(stdout="secret")

        retrieve_credential(
            CredentialId("my-drive"),
            CredentialProvider.COMMAND,
            command_template=["op", "read", "op://vault/{id}/password"],
            run=run,
        )

        assert ran == [["op", "read", "op://vault/my-drive/password"]]

    def test_expands_tilde_in_the_program_only(self) -> None:
        ran, run = _command_runner(stdout="secret")

        retrieve_credential(
            CredentialId("disk1"),
            CredentialProvider.COMMAND,
            command_template=["~/bin/get-pass", "~{id}"],
            run=run,
        )

        assert ran == [[str(Path("~/bin/get-pass").expanduser()), "~disk1"]]

    def test_raises_on_command_failure(self) -> None:
        _, run = _command_runner(returncode=1, stderr="not found")

        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(
                CredentialId("disk1"),
                CredentialProvider.COMMAND,
                command_template=["pass", "show", "nbkp/{id}"],
                run=run,
            )
        assert excinfo.value.kind == CredentialErrorKind.COMMAND_FAILED

    def test_default_runner_captures_stdout(self) -> None:
        """The real runner, with a harmless command: stdout is the secret."""
        result = retrieve_credential(
            CredentialId("disk1"),
            CredentialProvider.COMMAND,
            command_template=["printf", "%s\\n", "secret-{id}"],
        )
        assert result == SecretStr("secret-disk1")

    @pytest.mark.parametrize(
        ("stdout", "passphrase"),
        [
            ("secret\nlogin: me\nurl: example.com\n", "secret"),
            ("  spaced secret \n", "  spaced secret "),
            ("crlf-secret\r\n", "crlf-secret"),
            ("no-newline", "no-newline"),
        ],
    )
    def test_passphrase_is_first_line_of_output(
        self,
        stdout: str,
        passphrase: str,
    ) -> None:
        _, run = _command_runner(stdout=stdout)

        result = retrieve_credential(
            CredentialId("disk1"),
            CredentialProvider.COMMAND,
            command_template=["pass", "show", "nbkp/{id}"],
            run=run,
        )

        assert result == SecretStr(passphrase)

    def test_raises_when_executable_missing(self) -> None:
        """The real runner, with a command that does not exist."""
        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(
                CredentialId("disk1"),
                CredentialProvider.COMMAND,
                command_template=["nbkp-no-such-executable", "{id}"],
            )
        assert excinfo.value.kind == CredentialErrorKind.COMMAND_NOT_RUNNABLE
        assert excinfo.value.command == ["nbkp-no-such-executable", "disk1"]

    def test_raises_when_no_command_template(self) -> None:
        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(CredentialId("disk1"), CredentialProvider.COMMAND)
        assert excinfo.value.kind == CredentialErrorKind.COMMAND_MISSING


class TestRetrieveCredentialEmpty:
    def test_empty_env_var_is_rejected(self) -> None:
        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(
                CredentialId("disk1"),
                CredentialProvider.ENV,
                environ={"NBKP_PASSPHRASE_DISK1": ""},
            )
        assert excinfo.value.kind == CredentialErrorKind.EMPTY
        assert (excinfo.value.provider, excinfo.value.credential_id) == (
            CredentialProvider.ENV,
            CredentialId("disk1"),
        )

    @pytest.mark.parametrize("stdout", ["", "\n", "\nsecond line\n"])
    def test_command_printing_no_passphrase_is_rejected(self, stdout: str) -> None:
        _, run = _command_runner(stdout=stdout)

        with pytest.raises(CredentialError) as excinfo:
            retrieve_credential(
                CredentialId("disk1"),
                CredentialProvider.COMMAND,
                command_template=["pass", "show", "nbkp/{id}"],
                run=run,
            )
        assert excinfo.value.kind == CredentialErrorKind.EMPTY
        assert excinfo.value.provider == CredentialProvider.COMMAND


class TestCredentialCache:
    def test_caches_on_first_call(self) -> None:
        cache = CredentialCache()
        calls = 0

        def retrieve(pid: CredentialId) -> SecretStr:
            nonlocal calls
            calls += 1
            return SecretStr(f"secret-{pid}")

        result1 = cache.get_or_retrieve(CredentialId("disk1"), retrieve)
        result2 = cache.get_or_retrieve(CredentialId("disk1"), retrieve)
        assert result1 == SecretStr("secret-disk1")
        assert result2 == SecretStr("secret-disk1")
        assert calls == 1

    def test_different_ids_cached_separately(self) -> None:
        cache = CredentialCache()

        def retrieve(pid: CredentialId) -> SecretStr:
            return SecretStr(f"secret-{pid}")

        assert cache.get_or_retrieve(CredentialId("disk1"), retrieve) == SecretStr(
            "secret-disk1",
        )
        assert cache.get_or_retrieve(CredentialId("disk2"), retrieve) == SecretStr(
            "secret-disk2",
        )

    def test_clear_removes_all(self) -> None:
        cache = CredentialCache()
        calls = 0

        def retrieve(_pid: CredentialId) -> SecretStr:
            nonlocal calls
            calls += 1
            return SecretStr("secret")

        cache.get_or_retrieve(CredentialId("disk1"), retrieve)
        assert calls == 1
        cache.clear()
        cache.get_or_retrieve(CredentialId("disk1"), retrieve)
        assert calls == 2


def _cfg(
    *,
    provider: CredentialProvider = CredentialProvider.KEYRING,
    encrypted: dict[str, str] | None = None,
    plain: list[str] | None = None,
) -> Config:
    """Build a config whose volumes map slug -> passphrase-id (or no encryption)."""
    volumes: dict[str, Volume] = {
        slug: LocalVolume(
            slug=slug,
            path=f"/mnt/{slug}",
            mount=UdisksMountConfig(
                device_uuid=f"{i:08x}-0000-0000-0000-000000000000",
                encryption=LuksEncryptionConfig(passphrase_id=pid),
            ),
        )
        for i, (slug, pid) in enumerate(sorted((encrypted or {}).items()))
    }
    for slug in plain or []:
        volumes[slug] = LocalVolume(slug=slug, path=f"/mnt/{slug}")
    return Config(
        volumes=volumes,
        credential_provider=provider,
        credential_command=(
            ["pass", "show", "nbkp/{id}"]
            if provider is CredentialProvider.COMMAND
            else None
        ),
    )


class TestCollectCredentialUses:
    def test_groups_volumes_sharing_an_id(self) -> None:
        cfg = _cfg(encrypted={"a": "shared", "b": "shared", "c": "own"})
        assert collect_credential_uses(cfg) == {
            "shared": CredentialUses(volumes=(VolumeSlug("a"), VolumeSlug("b"))),
            "own": CredentialUses(volumes=(VolumeSlug("c"),)),
        }

    def test_ignores_unencrypted_and_unmanaged_volumes(self) -> None:
        cfg = _cfg(encrypted={"a": "only"}, plain=["b"])
        assert collect_credential_uses(cfg) == {
            "only": CredentialUses(volumes=(VolumeSlug("a"),)),
        }

    def test_covers_the_enabled_syncs(self) -> None:
        cfg = _cfg(encrypted={"a": "shared"})
        syncs = [
            CommandSyncConfig(
                slug=slug,
                source="in",
                command=["tool"],
                credentials={"A": "shared", "B": "shared", "C": own},
                enabled=enabled,
            )
            for slug, own, enabled in [("on", "own", True), ("off", "unused", False)]
        ]
        cfg = Config(
            volumes=cfg.volumes,
            sync_endpoints={"in": SyncEndpoint(slug="in", volume="a")},
            syncs={sync.slug: sync for sync in syncs},
        )

        assert collect_credential_uses(cfg) == {
            "shared": CredentialUses(
                volumes=(VolumeSlug("a"),),
                syncs=(SyncSlug("on"),),
            ),
            "own": CredentialUses(syncs=(SyncSlug("on"),)),
        }

    def test_empty_without_encrypted_volumes(self) -> None:
        assert collect_credential_uses(_cfg(plain=["a"])) == {}


class TestPrefetchCredentials:
    def test_retrieves_every_configured_id_once(self) -> None:
        cfg = _cfg(encrypted={"a": "shared", "b": "shared", "c": "own"})
        seen: list[str] = []

        def credential_fn(pid: CredentialId) -> SecretStr:
            seen.append(pid)
            return SecretStr("secret")

        results = prefetch_credentials(cfg, credential_fn)
        # Deduplicated by passphrase-id and ordered by id.
        assert seen == ["own", "shared"]
        assert [r.credential_id for r in results] == ["own", "shared"]
        assert all(r.success for r in results)
        assert [r.uses.volumes for r in results] == [("c",), ("a", "b")]

    def test_failure_is_reported_not_raised(self) -> None:
        cfg = _cfg(encrypted={"a": "present", "b": "absent"})

        def credential_fn(pid: CredentialId) -> SecretStr:
            if pid == "absent":
                raise CredentialError(
                    CredentialErrorKind.NOT_FOUND,
                    credential_id=pid,
                )
            return SecretStr("secret")

        results = {r.credential_id: r for r in prefetch_credentials(cfg, credential_fn)}
        assert results[CredentialId("present")].success
        assert results[CredentialId("present")].error is None
        assert not results[CredentialId("absent")].success
        error = results[CredentialId("absent")].error
        assert error is not None
        assert error.kind == CredentialErrorKind.NOT_FOUND

    def test_skipped_for_prompt_provider(self) -> None:
        cfg = _cfg(provider=CredentialProvider.PROMPT, encrypted={"a": "id"})
        calls: list[str] = []

        def credential_fn(credential_id: str) -> SecretStr:
            calls.append(credential_id)
            return SecretStr("unused")

        assert prefetch_credentials(cfg, credential_fn) == []
        assert calls == []
        assert prefetch_count(cfg) == 0

    @pytest.mark.parametrize(
        "provider",
        [
            CredentialProvider.KEYRING,
            CredentialProvider.ENV,
            CredentialProvider.COMMAND,
        ],
    )
    def test_enabled_for_non_interactive_providers(
        self,
        provider: CredentialProvider,
    ) -> None:
        cfg = _cfg(provider=provider, encrypted={"a": "id"})
        assert prefetch_count(cfg) == 1
        assert [
            r.credential_id for r in prefetch_credentials(cfg, lambda _: SecretStr("s"))
        ] == [
            "id",
        ]

    def test_callbacks_fire_per_id(self) -> None:
        cfg = _cfg(encrypted={"a": "one", "b": "two"})
        started: list[str] = []
        ended: list[tuple[str, bool]] = []

        prefetch_credentials(
            cfg,
            lambda _: SecretStr("secret"),
            on_prefetch_start=started.append,
            on_prefetch_end=lambda pid, r: ended.append((pid, r.success)),
        )
        assert started == ["one", "two"]
        assert ended == [("one", True), ("two", True)]

    def test_warms_the_shared_cache_so_unlock_does_not_retrieve_again(self) -> None:
        """Prefetch + unlock must hit the credential store once per id."""
        cfg = _cfg(encrypted={"a": "id"})
        retrievals: list[str] = []
        cache = CredentialCache()

        def credential_fn(pid: CredentialId) -> SecretStr:
            return cache.get_or_retrieve(
                pid,
                lambda p: (retrievals.append(p), SecretStr("s"))[1],
            )

        prefetch_credentials(cfg, credential_fn)
        credential_fn(CredentialId("id"))  # what mount_volume does at unlock time
        assert retrievals == ["id"]

    def test_no_encrypted_volumes_is_a_noop(self) -> None:
        cfg = _cfg(plain=["a"])
        assert prefetch_credentials(cfg, lambda _: SecretStr("s")) == []
        assert prefetch_count(cfg) == 0
