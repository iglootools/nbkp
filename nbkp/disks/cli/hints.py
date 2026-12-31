"""Hints the ``disks`` lifecycle commands print after a failed step."""

from collections.abc import Sequence

from rich.console import Console
from rich.text import Text

from nbkp.cliwiring.invocation import Invocation
from nbkp.config import (
    Config,
    VolumeSlug,
    folder_of,
    image_location,
    possible_holders,
    with_holders,
)
from nbkp.disks.mount_order import in_mount_order
from nbkp.mountengine.results import (
    MountFailureKind,
    MountResult,
    UmountResult,
    refused_by_polkit,
)


def print_auth_hint(
    results: Sequence[MountResult | UmountResult],
    invocation: Invocation,
) -> None:
    """Point at ``hosts setup`` when polkit refused a lifecycle step."""
    if refused_by_polkit(results):
        console = Console()
        console.print(
            "udisks refused the operation (no polkit rule). See how to set up the"
            " host with:",
        )
        # soft_wrap: the command must stay on one line to copy-paste.
        console.print(
            Text(
                invocation.command("hosts", "setup", endpoint_flags=False),
                style="bold",
            ),
            soft_wrap=True,
        )


def print_deps_hint(
    config: Config,
    results: Sequence[MountResult],
    invocation: Invocation,
) -> None:
    """Say which volumes to mount first, when an image or a folder needs them."""
    tried = {result.volume_slug for result in results}
    console = Console()
    for slug in (r.volume_slug for r in results if _lacks_image(config, r)):
        is_folder = folder_of(config.volumes[slug]) is not None
        what = "encrypted folder" if is_folder else "disk image"
        known = [
            holder
            for holder in in_mount_order(config.volumes)
            if holder in with_holders(config.volumes, [slug])
            and holder not in tried
            and config.volumes[holder].mount is not None
        ]
        possible = [h for h in possible_holders(config.volumes)[slug] if h not in tried]
        if known:
            console.print(
                Text(
                    f"The {what} of '{slug}' is on {_joined(known, 'and')}. Mount"
                    " that first, or all of it with:",
                ),
            )
            command = ("disks", "mount", "--volume", slug, "--mount-deps")
            # soft_wrap: the command must stay on one line to copy-paste.
            console.print(
                Text(invocation.command(*command), style="bold"),
                soft_wrap=True,
            )
        elif possible:
            console.print(
                Text(
                    f"The {what} of '{slug}' can be on"
                    f" {_joined(possible, 'or')}, which this did not mount. Mount the"
                    " right one first, or name it in the config of"
                    f" '{slug}' with on-volume, for --mount-deps to do so.",
                ),
            )


def _lacks_image(config: Config, result: MountResult) -> bool:
    return (
        result.failure_reason is MountFailureKind.DEVICE_NOT_PRESENT
        and image_location(config.volumes[result.volume_slug]) is not None
    )


def _joined(slugs: Sequence[VolumeSlug], word: str) -> str:
    return f" {word} ".join(f"'{slug}'" for slug in slugs)
