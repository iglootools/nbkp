"""Tests for AuthRules block accessors and polkit rule generation."""

import pytest

from nbkp.config import (
    Config,
    LocalVolume,
    LuksEncryptionConfig,
    UdisksMountConfig,
)
from nbkp.mountengine.udisks.auth import (
    POLKIT_RULES_PATH,
    UDISKS_ACTIONS,
    UDISKS_IMAGE_ACTIONS,
    UDISKS_LVM_ACTIONS,
    AuthRuleBlock,
    AuthRules,
    generate_auth_rules,
    generate_polkit_rules,
)


class TestAuthRulesBlocks:
    def test_polkit_block_present(self) -> None:
        rules = AuthRules(polkit="// rule")
        block = rules.polkit_block()
        assert block is not None
        assert block.name == "polkit rules"
        assert block.path == POLKIT_RULES_PATH
        assert block.content == "// rule"
        assert block.install_hint == f"Install to: {POLKIT_RULES_PATH}"

    def test_polkit_block_absent(self) -> None:
        rules = AuthRules(polkit=None)
        assert rules.polkit_block() is None

    def test_no_sudoers_field(self) -> None:
        """Udisks is authorized purely by polkit — there is no sudoers block."""
        assert not hasattr(AuthRules(polkit="// rule"), "sudoers")
        assert not hasattr(AuthRules(polkit="// rule"), "sudoers_block")

    def test_blocks_yields_polkit_only(self) -> None:
        rules = AuthRules(polkit="// p")
        names = [b.name for b in rules.blocks()]
        assert names == ["polkit rules"]

    def test_blocks_empty_when_no_content(self) -> None:
        assert list(AuthRules(polkit=None).blocks()) == []


class TestAuthRuleBlockInstallHint:
    def test_install_hint_format(self) -> None:
        block = AuthRuleBlock(name="polkit rules", path="/etc/foo", content="x")
        assert block.install_hint == "Install to: /etc/foo"


class TestGeneratePolkitRules:
    def test_contains_user(self) -> None:
        rule = generate_polkit_rules("backup")
        assert 'subject.user == "backup"' in rule

    def test_user_is_escaped(self) -> None:
        """A quote in the user name cannot break out of the JS string."""
        rule = generate_polkit_rules('evil" || true || "')
        assert r'subject.user == "evil\" || true || \""' in rule

    def test_contains_udisks_action_ids(self) -> None:
        rule = generate_polkit_rules("backup")
        assert "org.freedesktop.udisks2.filesystem-mount" in rule
        assert "org.freedesktop.udisks2.encrypted-unlock-system" in rule
        for action in UDISKS_ACTIONS:
            assert action in rule

    def test_install_path_referenced(self) -> None:
        assert POLKIT_RULES_PATH in generate_polkit_rules("backup")


def _config_with_mount(image: str | None = None) -> Config:
    return Config(
        volumes={
            "enc": LocalVolume(
                slug="enc",
                path="/mnt/enc",
                mount=UdisksMountConfig(
                    device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
                    image=image,
                    encryption=LuksEncryptionConfig(passphrase_id="enc"),
                ),
            ),
        },
    )


def _config_without_mount() -> Config:
    return Config(
        volumes={"plain": LocalVolume(slug="plain", path="/mnt/plain")},
    )


class TestGenerateAuthRules:
    def test_with_mount_volume_generates_polkit(self) -> None:
        rules = generate_auth_rules(_config_with_mount(), "backup")
        assert rules.polkit is not None
        assert 'subject.user == "backup"' in rules.polkit

    def test_without_mount_volume_no_rules(self) -> None:
        rules = generate_auth_rules(_config_without_mount(), "backup")
        assert rules.polkit is None
        assert list(rules.blocks()) == []

    def test_only_a_disk_image_is_granted_the_loop_actions(self) -> None:
        drive = generate_auth_rules(_config_with_mount(), "backup").polkit
        image = generate_auth_rules(_config_with_mount("/srv/docs.img"), "backup")
        assert drive is not None
        assert image.polkit is not None
        for action in UDISKS_IMAGE_ACTIONS:
            assert action not in drive
            assert action in image.polkit


@pytest.mark.parametrize("logical_volume", [None, "backups/docs"])
def test_only_a_config_with_a_logical_volume_may_manage_lvm(
    logical_volume: str | None,
) -> None:
    """The action allows more than nbkp needs, so no other config is granted it."""
    mount = UdisksMountConfig(
        device_uuid="5941f273-f73c-44c5-a3ef-fae7248db1b6",
        encryption=LuksEncryptionConfig(passphrase_id="docs"),
        logical_volume=logical_volume,
    )
    volume = LocalVolume(slug="docs", mount=mount)
    rules = generate_auth_rules(Config(volumes={"docs": volume}), "backup").polkit
    assert rules is not None
    [action] = UDISKS_LVM_ACTIONS
    assert (action in rules) == (logical_volume is not None)
