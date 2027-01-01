"""
The forge engine: finds the repositories of a forge's accounts, and mirrors them.

A forge is a server that hosts git repositories, such as GitHub. :mod:`.mirroring` runs
a sync, whichever forge it reads from. What differs between them is a package for each,
behind the protocol of :mod:`.engine`, and :mod:`.engines` picks one.
"""
