"""Writer interface. A writer turns a ModProject into a buildable mod tree.

Only one writer exists today (BaseLib, C#). If the game's modding format or
the preferred library changes, add another writer and select it with
ModProject.writer; nothing else in the editor has to change.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from ..models import ModProject


class ModWriter(ABC):
    name: str = ""

    @abstractmethod
    def write(self, project: ModProject, assets: Path, out_dir: Path,
              source_tree: Path | None = None) -> list[str]:
        """Write the mod into out_dir. Return the list of written paths
        (relative to out_dir)."""

    @abstractmethod
    def preview(self, project: ModProject, kind: str, ent_id: str) -> str:
        """Return the generated source text for one entity (for the GUI)."""


_WRITERS: dict[str, type[ModWriter]] = {}


def register(cls: type[ModWriter]) -> type[ModWriter]:
    _WRITERS[cls.name] = cls
    return cls


def get_writer(name: str) -> ModWriter:
    from . import baselib  # noqa: F401  (registers itself)
    if name not in _WRITERS:
        raise ValueError(f"unknown writer {name!r}; available: {sorted(_WRITERS)}")
    return _WRITERS[name]()
