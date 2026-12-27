"""
Finding the two config files on disk and loading them into a validated :class:`Config`.

``disks.yaml`` describes the hosts and the volumes, and stands on its own.
``syncs.yaml`` says what to back up between them. Both are in one directory.
"""

import os
import stat
from collections.abc import Callable, Mapping
from enum import StrEnum, auto
from pathlib import Path
from typing import Any, override

import yaml
from platformdirs import site_config_dir, user_config_dir
from pydantic import ValidationError
from yaml.constructor import ConstructorError

from nbkp.config.protocol import Config
from nbkp.config.xdg import resolve_xdg_dir

_APP = "nbkp"
DISKS_FILE = "disks.yaml"
SYNCS_FILE = "syncs.yaml"
_SECTIONS = {
    DISKS_FILE: (
        "credential-provider",
        "credential-command",
        "ssh-endpoints",
        "volumes",
    ),
    SYNCS_FILE: ("services", "sync-endpoints", "syncs"),
}
"""The sections that each file holds."""
_FORMER_FILE = "config.yaml"
"""The single file that held all of them, in earlier releases."""

type ConfigDirFn = Callable[[str], str]
"""Where the platform keeps an app's config directory, given the app name
(``platformdirs.user_config_dir`` / ``site_config_dir``)."""


class ConfigErrorKind(StrEnum):
    """Why the config could not be loaded: the ``kind`` of a :class:`ConfigError`."""

    FILE_NOT_FOUND = auto()
    NOT_A_DIRECTORY = auto()
    FORMER_FILE = auto()
    UNREADABLE = auto()
    NO_CONFIG_FOUND = auto()
    INVALID_YAML = auto()
    NOT_A_MAPPING = auto()
    MISPLACED_SECTION = auto()
    VALIDATION = auto()
    INVALID_SSH_CONFIG = auto()


class SyncsFile(StrEnum):
    """What to do with ``syncs.yaml``."""

    REQUIRED = auto()
    OPTIONAL = auto()
    """Read it if it is there."""
    IGNORED = auto()
    """Leave it, as what is about the drives alone must work without it."""


class ConfigError(Exception):
    """
    The config could not be loaded; *kind* says why.

    *path* is the file at fault (the SSH config for ``INVALID_SSH_CONFIG``),
    *searched* the paths looked through when no file was found, and *detail*
    the underlying error. The message users see is rendered by
    ``nbkp.config.output`` from these fields.
    """

    def __init__(
        self,
        kind: ConfigErrorKind,
        *,
        path: str | Path | None = None,
        searched: tuple[Path, ...] = (),
        detail: str | None = None,
    ) -> None:
        """Build the error from its kind and the context that explains it."""
        self.kind = kind
        self.path = path
        self.searched = searched
        self.detail = detail
        super().__init__(
            ": ".join(str(part) for part in (kind, path, detail) if part is not None),
        )


class _DuplicateKeyError(ConstructorError):
    """A key repeated within one YAML mapping, with the marks of both."""

    def __init__(self, mapping: yaml.MappingNode, key: yaml.ScalarNode) -> None:
        """Point at the mapping and at the repeated key."""
        super().__init__(
            "while constructing a mapping",
            mapping.start_mark,
            f"found duplicate key {key.value!r}",
            key.start_mark,
        )


class _UniqueKeyLoader(yaml.SafeLoader):
    """
    A ``SafeLoader`` that rejects a key repeated in one mapping.

    PyYAML keeps only the last value of a repeated key, so a copy-pasted sync
    whose key was not renamed, or a second ``syncs:`` block, would silently
    replace the first and its backup would never run. Keys a ``<<`` merge
    brings in may still be overridden, as YAML intends.
    """

    @override
    def construct_mapping(
        self,
        node: yaml.MappingNode,
        deep: bool = False,
    ) -> dict[Any, Any]:
        """Raise ``ConstructorError`` on a repeated key, else build the mapping."""
        scalar_keys = [
            key_node
            for key_node, _ in node.value
            if isinstance(key_node, yaml.ScalarNode)
            and key_node.tag != "tag:yaml.org,2002:merge"
        ]
        duplicate = next(
            (
                key_node
                for i, key_node in enumerate(scalar_keys)
                if any(
                    (key_node.tag, key_node.value) == (earlier.tag, earlier.value)
                    for earlier in scalar_keys[:i]
                )
            ),
            None,
        )
        match duplicate:
            case yaml.ScalarNode() as key_node:
                raise _DuplicateKeyError(node, key_node)
            case _:
                return super().construct_mapping(node, deep=deep)


def _config_search_dirs(
    environ: Mapping[str, str],
    home: Path,
    user_dir: ConfigDirFn,
    site_dir: ConfigDirFn,
) -> list[Path]:
    """
    Return the directories the config can be in, in priority order.

    Order: XDG > platform user config > platform site config.
    On Linux, XDG and platform user config resolve to the same path
    and are deduped (dict.fromkeys preserves insertion order).
    Added explicitly so that ~/.config/nbkp works on Mac OS X
    (for which user_config_dir(_APP) defaults to ~/Library/Application Support/nbkp).
    """
    candidates = [
        resolve_xdg_dir(environ, "XDG_CONFIG_HOME", home / ".config") / _APP,
        Path(user_dir(_APP)),
        Path(site_dir(_APP)),
    ]
    return list(dict.fromkeys(candidates))


def _is_config_file(path: Path) -> bool:
    """
    Return whether *path* is a regular file, raising when that cannot be told.

    Only a path that does not exist is absent: ``Path.is_file`` also answers
    False on a ``PermissionError``, which would report an unreadable config as
    missing, or silently fall through to a lower-priority one.

    Raises ``ConfigError(UNREADABLE)`` when the path cannot be stat'ed.
    """
    try:
        mode = path.stat().st_mode
    except FileNotFoundError, NotADirectoryError:
        return False
    except OSError as e:
        raise ConfigError(
            ConfigErrorKind.UNREADABLE,
            path=path,
            detail=e.strerror or str(e),
        ) from e
    else:
        return stat.S_ISREG(mode)


def _has_config(directory: Path) -> bool:
    """
    Return whether *directory* holds a config.

    Raises ``ConfigError(FORMER_FILE)`` when it only has the file that held all of it.
    """
    if any(_is_config_file(directory / name) for name in _SECTIONS):
        return True
    if _is_config_file(directory / _FORMER_FILE):
        raise ConfigError(ConfigErrorKind.FORMER_FILE, path=directory / _FORMER_FILE)
    return False


def find_config_dir(
    config_dir: str | Path | None = None,
    environ: Mapping[str, str] = os.environ,
    *,
    home: Path | None = None,
    user_dir: ConfigDirFn = user_config_dir,
    site_dir: ConfigDirFn = site_config_dir,
) -> Path:
    """
    Find the directory of the configuration files using search order.

    Order: explicit directory > XDG > platform user config > platform site config.
    The search reads *environ*, *home* (the user's home directory, by
    default the process's) and the platform directories, so a caller can
    keep it off the real ones.

    Raises ``ConfigError``: ``FILE_NOT_FOUND`` or ``NO_CONFIG_FOUND`` when
    no file exists, ``NOT_A_DIRECTORY`` when *config_dir* is a file, ``FORMER_FILE``
    when there is only a ``config.yaml``, and ``UNREADABLE`` when a candidate exists
    but cannot be stat'ed (the search stops there rather than loading another config).
    """
    if config_dir is not None:
        directory = Path(config_dir)
        if _is_config_file(directory):
            raise ConfigError(ConfigErrorKind.NOT_A_DIRECTORY, path=config_dir)
        if not _has_config(directory):
            path = directory / DISKS_FILE
            raise ConfigError(ConfigErrorKind.FILE_NOT_FOUND, path=path)
        return directory
    search = _config_search_dirs(
        environ,
        home if home is not None else Path.home(),
        user_dir,
        site_dir,
    )
    found = next((d for d in search if _has_config(d)), None)
    if found is None:
        raise ConfigError(ConfigErrorKind.NO_CONFIG_FOUND, searched=tuple(search))
    return found


def load_config(
    config_dir: str | Path | None = None,
    environ: Mapping[str, str] = os.environ,
    *,
    syncs: SyncsFile = SyncsFile.REQUIRED,
    home: Path | None = None,
    user_dir: ConfigDirFn = user_config_dir,
    site_dir: ConfigDirFn = site_config_dir,
) -> Config:
    """
    Load and validate the config files.

    Raises ``ConfigError`` when a file is missing or unreadable, is not a YAML
    mapping (a key repeated within one mapping counts as invalid YAML), has a section
    of the other one, or fails validation; ``kind`` says which.
    """
    directory = find_config_dir(
        config_dir,
        environ,
        home=home,
        user_dir=user_dir,
        site_dir=site_dir,
    )
    match syncs:
        case SyncsFile.REQUIRED:
            names = [DISKS_FILE, SYNCS_FILE]
        case SyncsFile.OPTIONAL if _is_config_file(directory / SYNCS_FILE):
            names = [DISKS_FILE, SYNCS_FILE]
        case SyncsFile.OPTIONAL | SyncsFile.IGNORED:
            names = [DISKS_FILE]
    raw = {
        key: value
        for name in names
        for key, value in _read_file(directory / name).items()
    }
    try:
        return Config.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(
            ConfigErrorKind.VALIDATION,
            path=_file_at_fault(directory, e),
            detail=str(e),
        ) from e


def _read_file(path: Path) -> dict[Any, Any]:
    """Return the sections of the config file at *path*."""
    try:
        with path.open(encoding="utf-8") as f:
            raw = yaml.load(f, Loader=_UniqueKeyLoader)  # noqa: S506 -- a SafeLoader subclass
    except FileNotFoundError as e:
        raise ConfigError(ConfigErrorKind.FILE_NOT_FOUND, path=path) from e
    except OSError as e:
        raise ConfigError(
            ConfigErrorKind.UNREADABLE,
            path=path,
            detail=e.strerror or str(e),
        ) from e
    except yaml.YAMLError as e:
        raise ConfigError(ConfigErrorKind.INVALID_YAML, path=path, detail=str(e)) from e
    except UnicodeDecodeError as e:
        raise ConfigError(
            ConfigErrorKind.INVALID_YAML,
            path=path,
            detail=f"not UTF-8 (byte {e.object[e.start]:#04x} at offset {e.start})",
        ) from e
    if not isinstance(raw, dict):
        raise ConfigError(ConfigErrorKind.NOT_A_MAPPING, path=path)
    misplaced = next(
        (key for key in raw if _file_of(key) not in {None, path.name}),
        None,
    )
    if misplaced is not None:
        raise ConfigError(
            ConfigErrorKind.MISPLACED_SECTION,
            path=path,
            detail=f"`{misplaced}` belongs in {_file_of(misplaced)}",
        )
    return raw


def _file_of(section: object) -> str | None:
    """Return the file *section* belongs in, ``None`` when nbkp does not know it."""
    # Validation accepts the names of the fields too.
    name = str(section).replace("_", "-")
    return next((file for file, names in _SECTIONS.items() if name in names), None)


def _file_at_fault(directory: Path, error: ValidationError) -> Path:
    """Return the file that every problem is in, or the directory of both."""
    files = {_file_of(e["loc"][0]) if e["loc"] else None for e in error.errors()}
    match [*files]:
        case [str() as name]:
            return directory / name
        case _:
            return directory
