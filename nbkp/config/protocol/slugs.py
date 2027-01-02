"""
The slugs of the config's entries: one type for each kind, and the rule they share.

A model's own ``slug`` applies :data:`SLUG_RULE`. A reference to another entry only
has its type: ``Config`` checks that the entry exists, and so that its slug is valid.
"""

from typing import NewType

from pydantic import Field

SshEndpointSlug = NewType("SshEndpointSlug", str)
"""Names an entry of ``ssh-endpoints``, or this machine (``LOCAL_HOST_SLUG``)."""

VolumeSlug = NewType("VolumeSlug", str)
"""Names an entry of ``volumes``."""

ServiceSlug = NewType("ServiceSlug", str)
"""Names an entry of ``services``."""

SyncEndpointSlug = NewType("SyncEndpointSlug", str)
"""Names an entry of ``sync-endpoints``."""

type SyncEndSlug = SyncEndpointSlug | ServiceSlug
"""Names one end of a sync. ``Config`` checks that only one entry has that slug."""

SyncSlug = NewType("SyncSlug", str)
"""Names an entry of ``syncs``."""

SLUG_RULE = Field(
    min_length=1,
    max_length=50,
    pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$",
)
"""What every slug has to match, for ``Annotated`` over the type of its kind."""
