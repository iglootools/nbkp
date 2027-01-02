"""
Finding the config files on disk and loading them into a validated :class:`Config`.

``disks.yaml`` describes the hosts and the volumes, and stands on its own.
``syncs.yaml`` says what to back up between them. Both are in one directory, and each
can have more files beside it, in ``disks.d/`` and ``syncs.d/``.
"""

import os
import stat
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum, auto
from functools import cached_property
from pathlib import Path
from typing import Any, override

import yaml
from platformdirs import site_config_dir, user_config_dir
from pydantic import ValidationError
from yaml.constructor import ConstructorError

from nbkp.config.protocol import Config, VolumeSlug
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
FRAGMENT_DIRS = {DISKS_FILE: "disks.d", SYNCS_FILE: "syncs.d"}
"""The directory of the files that add entries to each file."""
_SETTINGS = frozenset({"credential-provider", "credential-command"})
"""The sections about the whole config, which only the main file can have."""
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
    DUPLICATE_ENTRY = auto()
    """Two files define an entry of the same name."""
    WRONG_EXTENSION = auto()
    """A ``.yml`` file, which would otherwise be left out without a word."""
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
    *other_path* the one that has the same entry for ``DUPLICATE_ENTRY``,
    *searched* the paths looked through when no file was found, and *detail*
    the underlying error, or the entry. The message users see is rendered by
    ``nbkp.config.output`` from these fields.
    """

    def __init__(
        self,
        kind: ConfigErrorKind,
        *,
        path: str | Path | None = None,
        other_path: Path | None = None,
        searched: tuple[Path, ...] = (),
        detail: str | None = None,
    ) -> None:
        """Build the error from its kind and the context that explains it."""
        self.kind = kind
        self.path = path
        self.other_path = other_path
        self.searched = searched
        self.detail = detail
        super().__init__(
            ": ".join(str(part) for part in (kind, path, detail) if part is not None),
        )


@dataclass(frozen=True)
class ConfigFile:
    """One file of the config, and what is in it."""

    path: Path
    sections: Mapping[Any, Any]
    """What it holds, as it is written. An entry section is named in kebab-case."""

    def entries(self, section: str) -> Mapping[Any, Any]:
        """Return the entries of *section*, none when it is not a mapping."""
        found = self.sections.get(section)
        return found if isinstance(found, dict) else {}


@dataclass(frozen=True)
class LoadedConfig:
    """A config, and the files it was read from, in the order they were read."""

    config: Config
    files: tuple[ConfigFile, ...]

    @property
    def directory(self) -> Path:
        """Return the directory that has all of them."""
        # disks.yaml is always there, and read first.
        return self.files[0].path.parent

    @cached_property
    def volume_paths(self) -> Mapping[VolumeSlug, Path]:
        """Return the file that defines each volume."""
        return {
            slug: file.path for file in self.files for slug in file.entries("volumes")
        }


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
    """Load and validate the config files, as :func:`load_config_files` does."""
    return load_config_files(
        config_dir,
        environ,
        syncs=syncs,
        home=home,
        user_dir=user_dir,
        site_dir=site_dir,
    ).config


def load_config_files(
    config_dir: str | Path | None = None,
    environ: Mapping[str, str] = os.environ,
    *,
    syncs: SyncsFile = SyncsFile.REQUIRED,
    home: Path | None = None,
    user_dir: ConfigDirFn = user_config_dir,
    site_dir: ConfigDirFn = site_config_dir,
) -> LoadedConfig:
    """
    Load and validate the config files, and say which they are.

    An empty file is a valid one, that adds nothing. The config has a sync for each
    source to snapshot (:meth:`Config.with_in_place_snapshots`), which no file has.

    Raises ``ConfigError`` when a file is missing or unreadable, is not a YAML
    mapping (a key repeated within one mapping counts as invalid YAML), has a section
    that belongs in another one or an entry that another one has, or fails validation;
    ``kind`` says which.
    """
    directory = find_config_dir(
        config_dir,
        environ,
        home=home,
        user_dir=user_dir,
        site_dir=site_dir,
    )
    files = tuple(
        file
        for main in _main_files(directory, syncs)
        for file in (
            _read_file(directory / main, main),
            *(
                _read_file(path, main, is_fragment=True)
                for path in _fragments(directory / FRAGMENT_DIRS[main])
            ),
        )
    )
    try:
        config = Config.model_validate(_merge(files)).with_in_place_snapshots()
    except ValidationError as e:
        raise ConfigError(
            ConfigErrorKind.VALIDATION,
            path=_path_at_fault(directory, files, e),
            detail=str(e),
        ) from e
    return LoadedConfig(config, files)


def _main_files(directory: Path, syncs: SyncsFile) -> tuple[str, ...]:
    """Return which of ``disks.yaml`` and ``syncs.yaml`` to read."""
    match syncs:
        case SyncsFile.REQUIRED:
            return (DISKS_FILE, SYNCS_FILE)
        case SyncsFile.OPTIONAL if (
            _is_config_file(directory / SYNCS_FILE)
            # Without syncs.yaml, these are reported rather than left out.
            or _fragments(directory / FRAGMENT_DIRS[SYNCS_FILE])
        ):
            return (DISKS_FILE, SYNCS_FILE)
        case SyncsFile.OPTIONAL | SyncsFile.IGNORED:
            return (DISKS_FILE,)


def _fragments(directory: Path) -> tuple[Path, ...]:
    """
    Return the config files in *directory*, by name, none when it does not exist.

    Files that are hidden or have another extension are left out, such as the backups
    of an editor. Raises ``ConfigError``.
    """
    try:
        paths = sorted(directory.iterdir())
    except FileNotFoundError as e:
        if directory.is_symlink():
            raise ConfigError(
                ConfigErrorKind.UNREADABLE,
                path=directory,
                detail="it links to a directory that does not exist",
            ) from e
        return ()
    except OSError as e:
        raise ConfigError(
            ConfigErrorKind.UNREADABLE,
            path=directory,
            detail=e.strerror or str(e),
        ) from e
    shown = [path for path in paths if not path.name.startswith(".")]
    misnamed = next((path for path in shown if path.suffix == ".yml"), None)
    if misnamed is not None:
        raise ConfigError(ConfigErrorKind.WRONG_EXTENSION, path=misnamed)
    return tuple(path for path in shown if path.suffix == ".yaml")


def _read_file(path: Path, main: str, *, is_fragment: bool = False) -> ConfigFile:
    """Return the config file at *path*: *main*, or a fragment that adds to it."""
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
    match raw:
        case None:
            sections = dict[Any, Any]()
        case dict():
            sections = raw
        case _:
            raise ConfigError(ConfigErrorKind.NOT_A_MAPPING, path=path)
    misplaced = next(
        (
            key
            for key in sections
            if _file_of(key) not in {None, main}
            or (is_fragment and _section_name(key) in _SETTINGS)
        ),
        None,
    )
    if misplaced is not None:
        raise ConfigError(
            ConfigErrorKind.MISPLACED_SECTION,
            path=path,
            detail=f"`{misplaced}` belongs in {_file_of(misplaced)}",
        )
    named = _with_section_names(sections)
    return ConfigFile(
        path,
        # A section with nothing under it adds nothing, as an empty file does.
        {
            name: {} if value is None and _has_entries(name) else value
            for name, value in named.items()
        },
    )


def _has_entries(section: object) -> bool:
    """Return whether *section* is one that several files can add entries to."""
    return _file_of(section) is not None and _section_name(section) not in _SETTINGS


def _with_section_names(sections: Mapping[Any, Any]) -> dict[Any, Any]:
    """Return *sections* under one spelling, so that those of two files merge."""
    return {
        # With both spellings in one file, validation refuses the second.
        name
        if (name := _section_name(key)) not in sections and _file_of(key) is not None
        else key: value
        for key, value in sections.items()
    }


def _merge(files: Sequence[ConfigFile]) -> dict[Any, Any]:
    """
    Return the sections of all *files*, each with the entries of every file.

    Raises ``ConfigError`` when two files have the same entry.
    """
    _check_unique(files)
    names = dict.fromkeys(name for file in files for name in file.sections)
    return {
        name: _merge_values([f.sections[name] for f in files if name in f.sections])
        for name in names
    }


def _merge_values(values: Sequence[Any]) -> Any:  # noqa: ANN401 -- raw YAML
    """Return the entries of all *values*, or one that has none, for validation."""
    wrong = [value for value in values if not isinstance(value, dict)]
    return (
        wrong[0]
        if wrong
        else {slug: entry for value in values for slug, entry in value.items()}
    )


def _check_unique(files: Sequence[ConfigFile]) -> None:
    """Raise ``ConfigError`` when two of *files* have the same entry."""
    origins = [
        ((section, slug), file.path)
        for file in files
        for section in file.sections
        for slug in file.entries(section)
    ]
    counts = Counter(entry for entry, _ in origins)
    repeated = next((entry for entry, _ in origins if counts[entry] > 1), None)
    if repeated is not None:
        first, second, *_ = (path for entry, path in origins if entry == repeated)
        section, slug = repeated
        raise ConfigError(
            ConfigErrorKind.DUPLICATE_ENTRY,
            path=second,
            other_path=first,
            detail=f"{section}.{slug}",
        )


def _section_name(section: object) -> str:
    # Validation accepts the names of the fields too.
    return str(section).replace("_", "-")


def _file_of(section: object) -> str | None:
    """Return the file *section* belongs in, ``None`` when nbkp does not know it."""
    name = _section_name(section)
    return next((file for file, names in _SECTIONS.items() if name in names), None)


def _path_at_fault(
    directory: Path,
    files: Sequence[ConfigFile],
    error: ValidationError,
) -> Path:
    """Return the file that every problem is in, or the directory of all."""
    paths = {
        path
        for problem in error.errors()
        for path in _paths_of(files, problem["loc"]) or [directory]
    }
    match [*paths]:
        case [path]:
            return path
        case _:
            return directory


def _paths_of(files: Iterable[ConfigFile], loc: tuple[int | str, ...]) -> list[Path]:
    """Return the files that have what is at *loc* in the config."""
    section, slug, *_ = (*loc, None, None)
    having = [file for file in files if section in file.sections]
    defining = [file for file in having if slug in file.entries(str(section))]
    # A setting, or a section that is no mapping.
    others = [f for f in having if not isinstance(f.sections[section], dict)]
    return [file.path for file in defining or others or having]
