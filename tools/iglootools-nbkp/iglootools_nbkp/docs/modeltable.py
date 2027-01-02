"""
The table of a config model's fields: their config keys, types and defaults.

Why hand-rolled instead of a library?
    Existing Pydantic doc-gen tools (docdantic, mdantic, settings-doc,
    pydantic-settings-export) are MkDocs/Sphinx plugins designed to run inside
    a documentation build pipeline. They can't be invoked as a standalone
    function to produce a .md file with a --check mode. Our requirements
    (kebab-case aliases, hidden fields, discriminator overrides, interleaved
    prose sections) are too specific for any of them. The introspection code
    is ~120 lines and unlikely to need changes unless the model structure
    fundamentally changes.
"""

import builtins
import types
import typing
from enum import StrEnum
from typing import Any, TypeIs, get_args, get_origin

from iglootools.api import render_table
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from nbkp.config import (
    CommandSyncConfig,
    DatabaseSyncConfig,
    ForgeSyncConfig,
    GitSyncConfig,
    RcloneSyncConfig,
    RsyncSyncConfig,
)
from nbkp.config.protocol.volume import (
    ApfsMountConfig,
    DiskImageMountConfig,
    FscryptMountConfig,
    GocryptfsMountConfig,
    LocalVolume,
    LuksEncryptionConfig,
    RemoteVolume,
    UdisksMountConfig,
    VeraCryptEncryptionConfig,
    VeraCryptMountConfig,
)
from nbkp.kebab import kebab

# Fields auto-injected by validators, not part of the user-facing config
_HIDDEN_FIELDS = {"slug"}

_REQUIRED = "**required**"

# The default to document for the discriminators of unions: required in the YAML
# although each model gives it a default, since pydantic picks the model from it.
# An rsync sync is left out: a sync without a `type` is one, so its default is real.
_DISCRIMINATOR_DEFAULTS: dict[tuple[type[BaseModel], str], str] = {
    **dict.fromkeys(
        (
            (LocalVolume, "type"),
            (RemoteVolume, "type"),
            (LuksEncryptionConfig, "type"),
            (VeraCryptEncryptionConfig, "type"),
            (GitSyncConfig, "type"),
            (ForgeSyncConfig, "type"),
            (RcloneSyncConfig, "type"),
            (DatabaseSyncConfig, "type"),
            (CommandSyncConfig, "type"),
            (ApfsMountConfig, "engine"),
            (DiskImageMountConfig, "engine"),
            (VeraCryptMountConfig, "engine"),
            (GocryptfsMountConfig, "engine"),
            (FscryptMountConfig, "engine"),
        ),
        _REQUIRED,
    ),
    (UdisksMountConfig, "engine"): (
        f'{_REQUIRED} on a local volume, `"udisks"` on a remote one'
    ),
}

# The volume models do not describe their `type`.
_DISCRIMINATOR_DESCRIPTIONS: dict[tuple[type[BaseModel], str], str] = {
    (LocalVolume, "type"): "Volume type discriminator",
    (RemoteVolume, "type"): "Volume type discriminator",
}


def _constraints_str(info: FieldInfo) -> str:
    """Extract constraint annotations (ge, le) from field metadata."""
    constraints = [
        f"{operator} {bound}"
        for m in info.metadata
        for operator, bound in (
            (">=", getattr(m, "ge", None)),
            ("<=", getattr(m, "le", None)),
        )
        if bound is not None
    ]
    return f" ({', '.join(constraints)})" if constraints else ""


# Plain bool and a TypeIs to a known type: an inline isinstance() check would
# narrow the value to list[Unknown] or type[Unknown] wherever the value is used
# next.
def _is_empty_list(value: object) -> bool:
    return isinstance(value, list) and not value


def _is_model_class(annotation: object) -> TypeIs[type[BaseModel]]:
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def _is_enum_class(annotation: object) -> TypeIs[type[StrEnum]]:
    return isinstance(annotation, type) and issubclass(annotation, StrEnum)


_SCALAR_TYPES: dict[object, str] = {
    str: "string",
    int: "integer",
    float: "float",
    bool: "boolean",
}


def _keeping_constraints(info: FieldInfo, annotation: type[Any] | None) -> FieldInfo:
    """Return *info* narrowed to *annotation*, with its constraints kept."""
    inner = FieldInfo(annotation=annotation)
    inner.metadata = info.metadata
    return inner


def _literal_str(value: object) -> str:
    return f"`{str(value).lower()}`" if isinstance(value, bool) else f'`"{value}"`'


def _type_str(info: FieldInfo) -> str:
    annotation = info.annotation
    args = get_args(annotation)
    # Since 3.14, typing.Union is types.UnionType, so X | None also covers
    # Optional[X] and Union[...]: it shows as X, with X's constraints.
    non_none = [a for a in args if a is not type(None)]
    match (annotation, get_origin(annotation)):
        case (None, _):
            return "any"
        case (_, typing.Annotated):
            own = [m for a in args[1:] if isinstance(a, FieldInfo) for m in a.metadata]
            inner = _keeping_constraints(info, args[0])
            inner.metadata = [*inner.metadata, *own]
            return _type_str(inner)
        case (_, types.UnionType) if len(non_none) == 1:
            return _type_str(_keeping_constraints(info, non_none[0]))
        case (_, types.UnionType) if all(map(_is_model_class, non_none)):
            return "object"
        case (typing.NewType(__supertype__=type() as base), _):
            return _type_str(_keeping_constraints(info, base))
        case (typing.TypeAliasType(__value__=alias), _):
            return _type_str(_keeping_constraints(info, alias))
        case (_, typing.Literal):
            return " | ".join(_literal_str(value) for value in args)
        case (_, types.UnionType):
            # Two slugs of different kinds are both a string.
            members = (_keeping_constraints(info, member) for member in non_none)
            return " | ".join(dict.fromkeys(map(_type_str, members)))
        case (_, builtins.list):
            return (
                f"list of {_type_str(FieldInfo(annotation=args[0]))}s"
                if args
                else "list"
            )
        case (_, builtins.dict):
            return "object"
        case _ if _is_model_class(annotation):
            return "object"
        case _ if _is_enum_class(annotation):
            return " | ".join(_literal_str(kebab(member)) for member in annotation)
        case _ if annotation in _SCALAR_TYPES:
            return _SCALAR_TYPES[annotation] + _constraints_str(info)
        case _:
            return str(annotation)


def _factory_default_str(info: FieldInfo) -> str:
    factory_result = info.get_default(call_default_factory=True)
    match factory_result:
        case BaseModel():
            return "see below"
        case _ if _is_empty_list(factory_result):
            return "`[]`"
        case list():
            return f"`[{', '.join(factory_result)}]`"
        case _:
            return str(factory_result)


def _default_str(info: FieldInfo) -> str:
    default = info.default
    # bool before int: a bool is an int, and renders as true/false.
    match default:
        case _ if info.is_required():
            return _REQUIRED
        case None:
            return "`null`"
        case bool():
            return f"`{str(default).lower()}`"
        case int() | float():
            return f"`{default}`"
        case str():
            return f'`"{default}"`'
        case _ if _is_empty_list(default):
            return "`[]`"
        case _ if info.default_factory is not None:
            return _factory_default_str(info)
        case _:
            return str(default)


# What a validator accepts beyond what the model holds once it is loaded.
_TYPES_AS_WRITTEN: dict[tuple[type[BaseModel], str], str] = {
    (RsyncSyncConfig, "filters"): "list of strings or mappings",
}


def _table_row(
    model: type[BaseModel],
    name: str,
    info: FieldInfo,
) -> tuple[str, ...]:
    """Return the row documenting *model*'s field *name*, under its config key."""
    default = _DISCRIMINATOR_DEFAULTS.get((model, name)) or _default_str(info)
    description = (
        _DISCRIMINATOR_DESCRIPTIONS.get((model, name)) or info.description or ""
    )
    type_str = _TYPES_AS_WRITTEN.get((model, name)) or _type_str(info)
    return f"`{info.alias or name}`", type_str, default, description


def _type_first(model: type[BaseModel]) -> list[tuple[str, FieldInfo]]:
    """Return *model*'s fields, starting with the one that says what the entry is."""
    return sorted(model.model_fields.items(), key=lambda field: field[0] != "type")


def generate_table(model: type[BaseModel]) -> str:
    """Generate a markdown table from a Pydantic model's fields."""
    return render_table(
        ("Field", "Type", "Default", "Description"),
        (
            _table_row(model, name, info)
            for name, info in _type_first(model)
            # A field that only takes null is one this type does without
            if name not in _HIDDEN_FIELDS and info.annotation is not type(None)
        ),
    )
