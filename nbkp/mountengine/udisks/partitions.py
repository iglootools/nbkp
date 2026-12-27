"""
Opening the partitions that an unlocked volume holds.

The kernel makes no devices for the partitions of a device it maps, such as an unlocked
LUKS container. It does for a loop device, so udisks is asked for one on top. From there
on, the unlocked device is to its partitions what a disk image is to its own, and
:mod:`.image` reads its state. See "Partitions inside a volume" in docs/internals.md.
"""

import base64
import binascii
import subprocess
from array import array

from jeepney import DBusAddress, HeaderFields, MessageType, new_method_call
from jeepney.bus_messages import message_bus
from jeepney.low_level import Parser

from nbkp.config import Volume
from nbkp.mountengine.errors import DeviceProbeError
from nbkp.mountengine.udisks.commands import UDISKS, UDISKS_PATH, object_name
from nbkp.mountengine.udisks.device import CleartextDevice
from nbkp.remote.dispatch import VolumeCommandRunner
from nbkp.remote.endpoints import ResolvedEndpoints

PYTHON = "python3"
"""What runs the script on the host of the volume."""

# udisks opens the device and hands over the open file, which is given back to it to
# make the loop device. A file only goes through a socket, held open by one process: no
# tool that comes with systemd does that. Only the standard library, from Python 3.6 on.
# It takes three D-Bus messages, in base64, and prints the reply to the last one sent.
_ATTACH_SCRIPT = """\
import array, base64, os, socket, struct, sys

messages = [base64.b64decode(line) for line in sys.stdin.read().split()]
bus = socket.socket(socket.AF_UNIX)
bus.settimeout(60)
bus.connect("/run/dbus/system_bus_socket")

def say(line, expected):
    bus.sendall(line + b"\\r\\n")
    if expected and not bus.recv(4096).startswith(expected):
        sys.exit("the system bus refused the connection")

say(b"\\0AUTH EXTERNAL " + str(os.getuid()).encode().hex().encode(), b"OK")
say(b"NEGOTIATE_UNIX_FD", b"AGREE_UNIX_FD")
say(b"BEGIN", b"")
received = b""
files = array.array("i")

def receive():
    global received
    while True:
        if len(received) >= 16:
            order = "<" if received[:1] == b"l" else ">"
            body, _, fields = struct.unpack(order + "III", received[4:16])
            size = (16 + fields + 7) // 8 * 8 + body
            if len(received) >= size:
                message, received = received[:size], received[size:]
                return message
        data, extra, _, _ = bus.recvmsg(65536, socket.CMSG_SPACE(64))
        if not data:
            sys.exit("the system bus closed the connection")
        received += data
        for level, kind, content in extra:
            if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS):
                files.frombytes(content[: len(content) // 4 * 4])

for number, message in enumerate(messages):
    held = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, files)] if files else []
    bus.sendmsg([message], held)
    reply = receive()
    while reply[1] not in (2, 3):
        reply = receive()
    if reply[1] == 3:
        break
print(base64.b64encode(reply).decode())
"""

# What a device has unless told otherwise, and what a loop device is made with first.
_DEFAULT_SECTOR_SIZE = 512

_NO_INTERACTION = {"auth.no_user_interaction": ("b", True)}


def attach_partitions(
    volume: Volume,
    device: CleartextDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> subprocess.CompletedProcess[str]:
    """
    Give the unlocked *device* a loop device, with one for each partition it holds.

    The result reads as one of ``udisksctl``, so that it is retried and classified
    alike. Raises :class:`DeviceProbeError` when *device* cannot be read.
    """
    kernel_name = _probe(
        ["readlink", "-f", device.path],
        volume,
        resolved_endpoints,
        run=run,
    )
    result = run(
        [PYTHON, "-c", _ATTACH_SCRIPT],
        volume,
        resolved_endpoints,
        stdin="\n".join(
            base64.b64encode(message).decode()
            for message in build_attach_calls(
                kernel_name,
                read_sector_size(volume, device, resolved_endpoints, run=run),
            )
        ),
    )
    error = _error_in(result.stdout) if result.returncode == 0 else result.stderr
    return subprocess.CompletedProcess(
        result.args,
        result.returncode or (0 if error is None else 1),
        "",
        "" if error is None else f"Error attaching {device.path}: {error.strip()}\n",
    )


def build_attach_calls(kernel_name: str, sector_size: int) -> list[bytes]:
    """Return the D-Bus messages that make a loop device of *kernel_name*."""
    block = DBusAddress(
        f"{UDISKS_PATH}/block_devices/{object_name(kernel_name.rpartition('/')[2])}",
        UDISKS,
        f"{UDISKS}.Block",
    )
    manager = DBusAddress(f"{UDISKS_PATH}/Manager", UDISKS, f"{UDISKS}.Manager")
    options = {
        **_NO_INTERACTION,
        # Partition tables count in sectors. An older udisks ignores this option.
        "sector-size": ("t", sector_size),
    }
    return [
        message_bus.Hello().serialise(serial=1),
        new_method_call(
            block,
            "OpenDevice",
            "sa{sv}",
            ("rw", _NO_INTERACTION),
        ).serialise(serial=2),
        # The file is the one that the script received: this only counts it.
        new_method_call(manager, "LoopSetup", "ha{sv}", (0, options)).serialise(
            serial=3,
            fds=array("i"),
        ),
    ]


def read_sector_size(
    volume: Volume,
    device: CleartextDevice,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> int:
    """
    Return the sector size of *device*, in bytes.

    Raises :class:`DeviceProbeError` when it cannot be read.
    """
    return int(
        _probe(
            ["lsblk", "-dnro", "LOG-SEC", device.path],
            volume,
            resolved_endpoints,
            run=run,
        ),
    )


def needs_rescan(sector_size: int) -> bool:
    """
    Return whether the partitions have to be read again after attaching.

    The kernel reads them before udisks gives the loop device its sector size.
    """
    return sector_size != _DEFAULT_SECTOR_SIZE


def _probe(
    command: list[str],
    volume: Volume,
    resolved_endpoints: ResolvedEndpoints,
    *,
    run: VolumeCommandRunner,
) -> str:
    result = run(command, volume, resolved_endpoints, idempotent=True)
    if result.returncode != 0:
        raise DeviceProbeError(
            command=command[0],
            returncode=result.returncode,
            stderr=result.stderr.strip(),
        )
    return result.stdout.strip()


def _error_in(encoded: str) -> str | None:
    """Return the error udisks answered with, ``None`` when it attached the device."""
    try:
        messages = Parser().feed(base64.b64decode(encoded))
    except binascii.Error:
        messages = []
    match messages:
        case [reply] if reply.header.message_type is MessageType.method_return:
            return None
        case [reply]:
            name = reply.header.fields.get(HeaderFields.error_name)
            return ": ".join(map(str, [name, *reply.body[:1]]))
        case _:
            return "no reply from udisks"
