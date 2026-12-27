"""Tests for the polkit rules file of a host."""

import pytest

from nbkp.config import LuksEncryptionConfig, UdisksMountConfig
from nbkp.mountengine.udisks.auth import (
    FEATURE_ACTIONS,
    POLKIT_RULES_PATH,
    UDISKS_ACTIONS,
    AuthRuleBlock,
    UdisksFeature,
    features_of,
    generate_polkit_rules,
)

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"


def test_the_install_hint_names_the_file() -> None:
    block = AuthRuleBlock(name="polkit rules", path="/etc/foo", content="x")
    assert block.install_hint == "Install to: /etc/foo"


class TestGeneratePolkitRules:
    def test_user_is_escaped(self) -> None:
        """A quote in the user name cannot break out of the JS string."""
        rule = generate_polkit_rules({'evil" || true || "': ()})
        assert r'subject.user == "evil\" || true || \""' in rule

    def test_grants_what_a_drive_needs(self) -> None:
        rule = generate_polkit_rules({"backup": ()})
        assert 'subject.user == "backup"' in rule
        assert all(f'"{action}"' in rule for action in UDISKS_ACTIONS)
        assert POLKIT_RULES_PATH in rule

    @pytest.mark.parametrize("feature", UdisksFeature)
    def test_grants_the_actions_of_a_feature_only_with_it(
        self,
        feature: UdisksFeature,
    ) -> None:
        without = generate_polkit_rules({"backup": set(UdisksFeature) - {feature}})
        granted = generate_polkit_rules({"backup": [feature]})
        for action in FEATURE_ACTIONS[feature]:
            assert action not in without
            assert action in granted

    def test_each_user_is_granted_its_own_actions(self) -> None:
        rules = generate_polkit_rules({"alice": (), "bob": [UdisksFeature.LVM]})
        [_, alice, bob] = rules.split("polkit.addRule")
        assert 'subject.user == "alice"' in alice
        assert "manage-lvm" not in alice
        assert 'subject.user == "bob"' in bob
        assert "manage-lvm" in bob


@pytest.mark.parametrize(
    ("image", "logical_volume", "expected"),
    [
        (None, None, set()),
        ("/srv/docs.img", None, {UdisksFeature.DISK_IMAGE}),
        (None, "backups/docs", {UdisksFeature.LVM}),
        ("/srv/d.img", "b/d", {UdisksFeature.DISK_IMAGE, UdisksFeature.LVM}),
    ],
)
def test_a_mount_uses_only_the_features_it_names(
    image: str | None,
    logical_volume: str | None,
    expected: set[UdisksFeature],
) -> None:
    mount = UdisksMountConfig(
        device_uuid=_UUID,
        encryption=LuksEncryptionConfig(passphrase_id="docs"),
        image=image,
        logical_volume=logical_volume,
    )
    assert features_of(mount) == expected
