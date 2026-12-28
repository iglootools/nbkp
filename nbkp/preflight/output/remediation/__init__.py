"""
Per-error remediation instructions shown by ``preflight troubleshoot``.

One module per preflight layer, as :mod:`nbkp.preflight.status` has: :mod:`.ssh`,
:mod:`.volume`, :mod:`.endpoint` (source and destination) and :mod:`.sync`. What
they share is in :mod:`.common`.

Rendering is pure: facts that take live work to establish, such as the cleartext
device of an unlocked LUKS container, are gathered beforehand by
:mod:`nbkp.preflight.troubleshoot` and handed over as
:class:`~nbkp.preflight.issues.RemediationFacts`.
"""

from nbkp.preflight.output.remediation.common import (
    ERROR,
    HEADER,
    Lines,
    TroubleshootContext,
    cleartext_device,
    format_command,
    format_line,
)
from nbkp.preflight.output.remediation.endpoint import (
    format_destination_endpoint_error_fix,
    format_destination_endpoint_warning_fix,
    format_source_endpoint_error_fix,
)
from nbkp.preflight.output.remediation.ssh import (
    format_ssh_endpoint_error_fix,
    format_ssh_endpoint_warning_fix,
)
from nbkp.preflight.output.remediation.sync import format_sync_error_fix
from nbkp.preflight.output.remediation.volume import format_volume_error_fix

__all__ = [
    "ERROR",
    "HEADER",
    "Lines",
    "TroubleshootContext",
    "cleartext_device",
    "format_command",
    "format_destination_endpoint_error_fix",
    "format_destination_endpoint_warning_fix",
    "format_line",
    "format_source_endpoint_error_fix",
    "format_ssh_endpoint_error_fix",
    "format_ssh_endpoint_warning_fix",
    "format_sync_error_fix",
    "format_volume_error_fix",
]
