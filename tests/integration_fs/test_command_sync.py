"""Integration tests: command syncs through the run pipeline, on local directories."""

import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr

from nbkp.backup.pipeline import RunOutcome, run_backup
from nbkp.cliwiring.runtime import Runtime
from nbkp.config import (
    CommandSyncConfig,
    Config,
    CredentialProvider,
    LocalVolume,
    RsyncSyncConfig,
    SyncConfig,
    SyncEndpoint,
    SyncSlug,
)
from nbkp.credentials import PromptFn
from nbkp.lockfile import LOCK_FILE
from nbkp.policy import Strictness
from nbkp.preflight import SyncErrorKind
from nbkp.sync import (
    RunOptions,
    SyncFailureKind,
    SyncOutcome,
    SyncResult,
    SyncWarningKind,
)
from nbkp.sync.testkit.seed import create_seed_sentinels


def _config(tmp_path: Path, *syncs: SyncConfig) -> Config:
    """Return *syncs* over endpoints ``a``, ``b`` and ``c``; ``a/data`` has text."""
    config = Config(
        volumes={"v": LocalVolume(slug="v", path=str(tmp_path / "v"))},
        sync_endpoints={
            slug: SyncEndpoint(slug=slug, volume="v", subdir=slug) for slug in "abc"
        },
        syncs={sync.slug: sync for sync in syncs},
    )
    (tmp_path / "v").mkdir()
    create_seed_sentinels(config)
    (tmp_path / "v" / "a").mkdir(exist_ok=True)
    (tmp_path / "v" / "a" / "data").write_text("hello")
    return config


def _command(
    *command: str,
    slug: str = "s",
    source: str | None = None,
    destination: str | None = None,
    requires: tuple[str, ...] = (),
    available_when: tuple[str, ...] = (),
    dry_run_args: tuple[str, ...] = (),
) -> CommandSyncConfig:
    return CommandSyncConfig(
        slug=slug,
        source=source,
        destination=destination,
        command=list(command),
        requires=list(requires),
        available_when=list(available_when),
        dry_run_args=list(dry_run_args),
    )


def _no_prompt(credential_id: str) -> SecretStr:
    pytest.fail(f"asked for {credential_id}")


def _run(
    config: Config,
    tmp_path: Path,
    *,
    dry_run: bool = False,
    strictness: Strictness = Strictness.IGNORE_INACTIVE,
    environ: Mapping[str, str] | None = None,
    prompt: PromptFn = _no_prompt,
) -> RunOutcome:
    return run_backup(
        config,
        RunOptions(
            clock=lambda: datetime(2026, 3, 6, tzinfo=UTC),
            platform=sys.platform,
            resolved_endpoints={},
            dry_run=dry_run,
            strictness=strictness,
        ),
        Runtime(
            environ={"XDG_STATE_HOME": str(tmp_path / "state"), **(environ or {})},
            prompt_credential=prompt,
        ),
        lock_file=tmp_path / LOCK_FILE,
    )


def _results(outcome: RunOutcome) -> dict[SyncSlug, SyncResult]:
    return {r.sync_slug: r for r in outcome.pipeline.results}


def test_a_command_feeds_the_syncs_after_it(tmp_path: Path) -> None:
    """Run fetch (no source) → b → rsync → c → send (no destination)."""
    sent = tmp_path / "sent"
    config = _config(
        tmp_path,
        _command("cp", "{source}/fetched", str(sent), slug="send", source="c"),
        RsyncSyncConfig(slug="copy", source="b", destination="c"),
        _command(
            "sh",
            "-c",
            'echo fetched > "$1/fetched"',
            "sh",
            "{destination}",
            slug="fetch",
            destination="b",
        ),
    )

    results = _results(_run(config, tmp_path))

    assert list(results) == ["fetch", "copy", "send"]
    assert all(r.success for r in results.values()), results
    assert sent.read_text() == "fetched\n"


def test_a_command_that_fails_fails_the_sync_and_cancels_those_after(
    tmp_path: Path,
) -> None:
    config = _config(
        tmp_path,
        _command("sh", "-c", "echo broken >&2; exit 3", slug="first", destination="b"),
        RsyncSyncConfig(slug="second", source="b", destination="c"),
    )

    results = _results(_run(config, tmp_path))

    assert results[SyncSlug("first")].failure is SyncFailureKind.COMMAND
    assert results[SyncSlug("first")].exit_code == 3
    assert results[SyncSlug("first")].output == "broken\n"
    assert results[SyncSlug("second")].outcome is SyncOutcome.CANCELLED


@pytest.mark.parametrize(
    ("sync", "lost"),
    [
        (_command("rm", "{destination}/.nbkp-dst", destination="b"), "b: .nbkp-dst"),
        (_command("rm", "{source}/.nbkp-src", source="a"), "a: .nbkp-src"),
    ],
)
def test_a_command_that_deletes_a_sentinel_fails_the_sync(
    tmp_path: Path,
    sync: CommandSyncConfig,
    lost: str,
) -> None:
    """The next runs would skip the sync as absent, without failing."""
    result = _results(_run(_config(tmp_path, sync), tmp_path))[SyncSlug("s")]

    assert result.failure is SyncFailureKind.SENTINEL_LOST
    assert result.lost_sentinel == lost


def test_a_dry_run_does_not_run_a_command_without_dry_run_args(tmp_path: Path) -> None:
    config = _config(tmp_path, _command("touch", "{source}/ran", source="a"))

    outcome = _run(config, tmp_path, dry_run=True)

    result = _results(outcome)[SyncSlug("s")]
    assert result.success
    assert result.exit_code is None
    assert [w.kind for w in result.warnings] == [SyncWarningKind.NOT_PREVIEWED]
    assert not (tmp_path / "v" / "a" / "ran").exists()
    [plan] = outcome.pipeline.attempted_plans()
    assert plan.transfer_args == ("touch", f"{tmp_path}/v/a/ran")


def test_a_dry_run_runs_the_command_with_its_dry_run_args(tmp_path: Path) -> None:
    sync = _command("echo", "run", source="a", dry_run_args=("--dry-run",))
    config = _config(tmp_path, sync)

    result = _results(_run(config, tmp_path, dry_run=True))[SyncSlug("s")]

    assert result.output == "run --dry-run\n"
    assert result.warnings == ()


@pytest.mark.parametrize(
    "sync",
    [
        _command("nbkp-no-such-tool", source="a"),
        _command("true", source="a", requires=("nbkp-no-such-tool",)),
    ],
)
def test_a_missing_program_blocks_only_the_sync_that_needs_it(
    tmp_path: Path,
    sync: CommandSyncConfig,
) -> None:
    config = _config(
        tmp_path,
        sync,
        RsyncSyncConfig(slug="other", source="a", destination="b"),
    )

    outcome = _run(config, tmp_path)

    status = outcome.pipeline.preflight.sync_statuses[SyncSlug("s")]
    assert status.errors == [SyncErrorKind.ENGINE_TOOL_UNAVAILABLE]
    assert status.missing_programs == ("nbkp-no-such-tool",)
    results = _results(outcome)
    assert results[SyncSlug("s")].outcome is SyncOutcome.SKIPPED
    assert results[SyncSlug("other")].success


def test_a_service_that_does_not_answer_skips_the_sync_and_those_after(
    tmp_path: Path,
) -> None:
    config = _config(
        tmp_path,
        _command("true", slug="fetch", destination="b", available_when=("false",)),
        RsyncSyncConfig(slug="copy", source="b", destination="c"),
    )

    outcome = _run(config, tmp_path)

    results = _results(outcome)
    assert results[SyncSlug("fetch")].failure is SyncFailureKind.INACTIVE
    assert results[SyncSlug("copy")].outcome is SyncOutcome.CANCELLED
    assert not outcome.failed
    assert _run(config, tmp_path, strictness=Strictness.IGNORE_NONE).failed


def _login_config(tmp_path: Path, provider: CredentialProvider) -> Config:
    """Return a sync that saves the length of its token and prints the token."""
    script = 'printf %s "${#TOKEN}" > "$1/length"; echo "token: $TOKEN"'
    login = _command("sh", "-c", script, "sh", "{destination}", destination="b")
    config = _config(
        tmp_path,
        login.model_copy(update={"credentials": {"TOKEN": "a-token"}}),
        RsyncSyncConfig(slug="other", source="a", destination="c"),
    )
    return config.model_copy(update={"credential_provider": provider})


def test_a_command_gets_its_credentials_and_cannot_show_them(tmp_path: Path) -> None:
    config = _login_config(tmp_path, CredentialProvider.ENV)

    outcome = _run(config, tmp_path, environ={"NBKP_PASSPHRASE_A_TOKEN": "s3cret"})

    result = _results(outcome)[SyncSlug("s")]
    assert result.success
    assert (tmp_path / "v" / "b" / "length").read_text() == "6"
    assert result.output == "token: ***\n"
    assert "s3cret" not in repr(outcome)


def test_a_missing_credential_fails_the_run_after_the_other_syncs(
    tmp_path: Path,
) -> None:
    outcome = _run(_login_config(tmp_path, CredentialProvider.ENV), tmp_path)

    status = outcome.pipeline.preflight.sync_statuses[SyncSlug("s")]
    assert status.errors == [SyncErrorKind.CREDENTIAL_UNAVAILABLE]
    results = _results(outcome)
    assert results[SyncSlug("s")].outcome is SyncOutcome.SKIPPED
    assert results[SyncSlug("other")].success
    assert outcome.failed


@pytest.mark.parametrize(
    ("typed", "failure"),
    [("s3cret", None), ("", SyncFailureKind.CREDENTIAL)],
)
def test_the_prompt_provider_asks_when_the_command_is_about_to_run(
    tmp_path: Path,
    typed: str,
    failure: SyncFailureKind | None,
) -> None:
    asked: list[str] = []

    def prompt(credential_id: str) -> SecretStr:
        asked.append(credential_id)
        return SecretStr(typed)

    config = _login_config(tmp_path, CredentialProvider.PROMPT)
    result = _results(_run(config, tmp_path, prompt=prompt))[SyncSlug("s")]

    assert asked == ["a-token"]
    assert result.failure is failure
    assert result.missing_credential == (None if failure is None else "a-token")


def test_a_dry_run_that_only_shows_the_command_never_prompts(tmp_path: Path) -> None:
    config = _login_config(tmp_path, CredentialProvider.PROMPT)

    outcome = _run(config, tmp_path, dry_run=True)

    [plan] = [p for p in outcome.pipeline.attempted_plans() if p.sync_slug == "s"]
    assert plan.credentials == {"TOKEN": "a-token"}
