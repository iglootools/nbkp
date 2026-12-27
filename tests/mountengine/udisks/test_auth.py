"""Tests for the polkit rules file of a host."""

import pytest

from nbkp.config import (
    LocalVolume,
    LuksEncryptionConfig,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
)
from nbkp.mountengine.udisks.auth import (
    FEATURE_ACTIONS,
    POLKIT_RULES_PATH,
    UDISKS_ACTIONS,
    AuthRuleBlock,
    UdisksFeature,
    features_of,
    generate_polkit_rules,
    opened_ids,
)

_UUID = "5941f273-f73c-44c5-a3ef-fae7248db1b6"


def test_the_install_hint_names_the_file() -> None:
    block = AuthRuleBlock(name="polkit rules", path="/etc/foo", content="x")
    assert block.install_hint == "Install to: /etc/foo"


class TestGeneratePolkitRules:
    def test_user_is_escaped(self) -> None:
        """A quote in the user name cannot break out of the JS string."""
        rule = generate_polkit_rules({'evil" || true || "': ()})
        assert r'subject.user != "evil\" || true || \""' in rule

    def test_grants_what_a_drive_needs(self) -> None:
        rule = generate_polkit_rules({"backup": ()})
        assert 'subject.user != "backup"' in rule
        assert all(f'"{action}"' in rule for action in UDISKS_ACTIONS)
        assert POLKIT_RULES_PATH in rule

    @pytest.mark.parametrize("feature", FEATURE_ACTIONS)
    def test_grants_the_actions_of_a_feature_only_with_it(
        self,
        feature: UdisksFeature,
    ) -> None:
        others = {
            action
            for other in set(UdisksFeature) - {feature}
            for action in FEATURE_ACTIONS.get(other, ())
        }
        without = generate_polkit_rules({"backup": set(UdisksFeature) - {feature}})
        granted = generate_polkit_rules({"backup": [feature]})
        for action in FEATURE_ACTIONS[feature]:
            assert (f'"{action}"' in without) == (action in others)
            assert f'"{action}"' in granted

    def test_an_action_of_two_features_is_granted_once(self) -> None:
        rules = generate_polkit_rules({"backup": list(UdisksFeature)})
        assert rules.count('"org.freedesktop.udisks2.loop-setup"') == 1

    def test_each_user_is_granted_its_own_actions(self) -> None:
        rules = generate_polkit_rules({"alice": (), "bob": [UdisksFeature.LVM]})
        [_, alice, bob] = rules.split("polkit.addRule")
        assert 'subject.user != "alice"' in alice
        assert "manage-lvm" not in alice
        assert 'subject.user != "bob"' in bob
        assert "manage-lvm" in bob

    def test_says_why_it_reaches_what_others_opened(self) -> None:
        """Whoever reviews the file may not have read the usage guide."""
        assert "// Those in -others are" in generate_polkit_rules({"backup": ()})

    def test_lvm_is_granted_for_some_operations_only(self) -> None:
        rules = generate_polkit_rules({"backup": [UdisksFeature.LVM]})
        listed = rules.partition("];")[0]
        assert "manage-lvm" not in listed
        assert 'action.lookup("polkit.message")' in rules

    def test_only_the_volumes_that_hold_partitions_can_be_opened(self) -> None:
        opened = ["CRYPT-TCRYPT-"]
        rules = generate_polkit_rules(
            {"backup": [UdisksFeature.INNER_PARTITION]},
            opened,
        )
        assert "open-device" not in rules.partition("];")[0]
        assert '["CRYPT-TCRYPT-"].some(' in rules
        assert "open-device" not in generate_polkit_rules({"backup": ()}, opened)


_LUKS = LuksEncryptionConfig(passphrase_id="docs")
_DIGITS = _UUID.replace("-", "")


@pytest.mark.parametrize(
    ("mount", "expected"),
    [
        ({"device_uuid": _UUID, "encryption": _LUKS}, ()),
        (
            {"device_uuid": _UUID.upper(), "encryption": _LUKS, "volume_uuid": _UUID},
            (f"CRYPT-LUKS1-{_DIGITS}-", f"CRYPT-LUKS2-{_DIGITS}-"),
        ),
        (
            {
                "image": "/srv/a.hc",
                "encryption": VeraCryptEncryptionConfig(passphrase_id="docs"),
                "volume_uuid": _UUID,
            },
            ("CRYPT-TCRYPT-",),
        ),
    ],
)
def test_a_volume_opens_only_what_holds_its_partition(
    mount: dict[str, object],
    expected: tuple[str, ...],
) -> None:
    config = UdisksMountConfig.model_validate(mount)
    assert opened_ids(LocalVolume(slug="v", mount=config)) == expected


@pytest.mark.parametrize(
    ("path", "mount", "expected"),
    [
        (None, {}, set()),
        ("/mnt/docs", {}, {UdisksFeature.FIXED_PATH}),
        (None, {"encryption": _LUKS}, {UdisksFeature.ENCRYPTION}),
        (None, {"image": "/srv/docs.img"}, {UdisksFeature.DISK_IMAGE}),
        (
            None,
            {"encryption": _LUKS, "logical_volume": "backups/docs"},
            {UdisksFeature.ENCRYPTION, UdisksFeature.LVM},
        ),
        (
            None,
            {"encryption": _LUKS, "volume_uuid": _UUID},
            {UdisksFeature.ENCRYPTION, UdisksFeature.INNER_PARTITION},
        ),
    ],
)
def test_a_volume_uses_only_the_features_it_names(
    path: str | None,
    mount: dict[str, object],
    expected: set[UdisksFeature],
) -> None:
    config = UdisksMountConfig.model_validate({"device_uuid": _UUID, **mount})
    assert features_of(LocalVolume(slug="v", path=path, mount=config)) == expected


def test_a_volume_udisks_does_not_mount_uses_nothing_of_it() -> None:
    assert features_of(LocalVolume(slug="v", path="/mnt/docs")) is None
