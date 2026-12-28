"""
Unlocking a VeraCrypt volume, by calling udisks over D-Bus.

``udisksctl`` cannot: it has no option for a PIM, and udisks ignores the passphrase it
reads from a key file unless the volume is LUKS or BitLocker. The call goes through
``systemd-stdio-bridge``, which keeps the passphrase out of the process list.
See "VeraCrypt on Linux" in docs/internals.md.
"""

import base64
import binascii
import re
import subprocess
from dataclasses import dataclass
from pathlib import PurePath

from jeepney import DBusAddress, HeaderFields, Message, MessageType, new_method_call
from jeepney.bus_messages import message_bus
from jeepney.low_level import Parser
from pydantic import SecretStr

from nbkp.config import Volume
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.udisks.device import VolumeDevice
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints

# udisks tries every key derivation VeraCrypt has before it refuses a passphrase: 12 s
# on a fast machine.
_REPLY_TIMEOUT_S = 180

# The bridge stops as soon as its input ends, even before the reply, so the pipe stays
# open until there is one. Base64, because nbkp exchanges text with a host and D-Bus
# messages are binary. The passphrase only goes through pipes, never a file.
_CALL_SCRIPT = """\
work=$(mktemp -d) || exit 1
trap 'rm -rf "$work"' EXIT
mkfifo "$work/in" || exit 1
systemd-stdio-bridge <"$work/in" >"$work/out" & bridge=$!
exec 3>"$work/in"
base64 -d >&3
left=$(($1 * 5))
while [ "$left" -gt 0 ] && kill -0 "$bridge" 2>/dev/null; do
    LC_ALL=C grep -q -e block_devices/ -e Error "$work/out" && break
    left=$((left - 1))
    sleep 0.2
done
exec 3>&-
wait "$bridge"
code=$?
base64 "$work/out"
exit "$code"
"""

_HELLO_SERIAL = 1
_UNLOCK_SERIAL = 2

_UDISKS = "org.freedesktop.UDisks2"
_BLOCK_DEVICES = "/org/freedesktop/UDisks2/block_devices"
_ESCAPED = re.compile(r"_([0-9a-f]{2})")


@dataclass(frozen=True)
class _Reply:
    """What udisks answered: the object of the unlocked device, or an error."""

    unlocked: str | None = None
    error: str | None = None


def unlock_veracrypt(
    device: VolumeDevice,
    passphrase: SecretStr,
    pim: int | None,
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> subprocess.CompletedProcess[str]:
    """
    Unlock the VeraCrypt volume on *device*.

    The result reads as the one of ``udisksctl unlock``, so that it is retried and
    classified alike. Raises :class:`DeviceProbeError` when it leads nowhere.
    """
    resolved = run(
        ["readlink", "-f", device.path],
        volume,
        resolved_endpoints,
        idempotent=True,
    )
    if resolved.returncode != 0:
        raise DeviceProbeError(
            command="readlink",
            returncode=resolved.returncode,
            stderr=resolved.stderr.strip(),
        )
    call = build_unlock_call(resolved.stdout.strip(), passphrase, pim)
    result = run(
        ["sh", "-c", _CALL_SCRIPT, "sh", str(_REPLY_TIMEOUT_S)],
        volume,
        resolved_endpoints,
        stdin=base64.b64encode(call).decode(),
    )
    match _parse_reply(result.stdout):
        case _Reply(unlocked=str() as unlocked):
            return subprocess.CompletedProcess(
                result.args,
                0,
                f"Unlocked {device.path} as {_device_of(unlocked)}.\n",
                "",
            )
        case _Reply(error=str() as error):
            message = error
        case _:
            message = result.stderr.strip() or "no reply from udisks"
    return subprocess.CompletedProcess(
        result.args,
        result.returncode or 1,
        "",
        f"Error unlocking {device.path}: {message}\n",
    )


def build_unlock_call(device: str, passphrase: SecretStr, pim: int | None) -> bytes:
    """
    Return what a D-Bus client sends to have udisks unlock *device*.

    *device* is a kernel name such as ``/dev/sdb1``, which udisks names its object
    after.
    """
    options = {
        "auth.no_user_interaction": ("b", True),
        **({"pim": ("u", pim)} if pim is not None else {}),
    }
    unlock = new_method_call(
        DBusAddress(_object_path(device), _UDISKS, f"{_UDISKS}.Encrypted"),
        "Unlock",
        "sa{sv}",
        (passphrase.get_secret_value(), options),
    )
    return b"".join(
        [
            b"\0AUTH EXTERNAL\r\nDATA\r\nBEGIN\r\n",
            message_bus.Hello().serialise(serial=_HELLO_SERIAL),
            unlock.serialise(serial=_UNLOCK_SERIAL),
        ],
    )


def _object_path(device: str) -> str:
    # As udisks names it: "/dev/dm-0" is "dm_2d0".
    name = re.sub(
        r"[^A-Za-z0-9]",
        lambda char: f"_{ord(char[0]):02x}",
        PurePath(device).name,
    )
    return f"{_BLOCK_DEVICES}/{name}"


def _device_of(object_path: str) -> str:
    name = _ESCAPED.sub(
        lambda code: chr(int(code[1], 16)),
        PurePath(object_path).name,
    )
    return f"/dev/{name}"


def _parse_reply(encoded: str) -> _Reply | None:
    """Return the answer to the unlock, ``None`` when there is none."""
    try:
        received = base64.b64decode(encoded)
    except binascii.Error:
        return None
    # The authentication is lines of text, the last of which is "OK <server id>".
    messages = re.split(rb"(?:^|\n)OK [0-9a-f]*\r\n", received, maxsplit=1)[1:]
    return next(
        (
            _read_reply(message)
            for binary in messages
            for message in Parser().feed(binary)
            if message.header.fields.get(HeaderFields.reply_serial) == _UNLOCK_SERIAL
        ),
        None,
    )


def _read_reply(message: Message) -> _Reply:
    match message.header.message_type:
        case MessageType.method_return:
            return _Reply(unlocked=message.body[0])
        case _:
            name = message.header.fields.get(HeaderFields.error_name)
            return _Reply(error=": ".join(map(str, [name, *message.body[:1]])))
