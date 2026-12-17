"""Vault path safety and file naming.

Every path that reaches the filesystem goes through :class:`VaultPaths`, which
rejects absolute paths, ``..`` components, NUL bytes, protected folders and
symlinks that resolve outside the vault.
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path, PurePosixPath

from ..errors import ErrorCode, Stage, VideoKnowledgeError

# Characters Obsidian rejects in file names or that break [[wikilinks]].
_FORBIDDEN = re.compile(r'[\\/:*?"<>|#^\[\]\x00-\x1f\x7f]')
_SPACES = re.compile(r"\s+")
_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
PROTECTED_DIRS = (".obsidian", ".trash", ".git")
_MAX_NAME_BYTES = 200  # most filesystems allow 255 bytes per name; leave room for suffixes


def _folded(part: str) -> str:
    """Comparison key for folder names: case-insensitive, ignoring trailing dots/spaces."""
    return part.casefold().rstrip(" .")


_PROTECTED_FOLDED = frozenset(_folded(p) for p in PROTECTED_DIRS)


def _reject(message: str) -> VideoKnowledgeError:
    return VideoKnowledgeError(
        ErrorCode.PATH_REJECTED,
        message,
        recovery="Use a path relative to the vault root, e.g. 'Knowledge/AI/Agent Memory.md'.",
        stage=Stage.WRITING,
    )


def safe_filename(title: str, *, max_length: int = 120) -> str:
    """Readable, link-safe file stem (no extension)."""
    text = unicodedata.normalize("NFC", title or "")
    text = _FORBIDDEN.sub(" ", text)
    text = _SPACES.sub(" ", text).strip().strip(".").strip()
    if len(text) > max_length:
        cut = text[:max_length]
        text = cut.rsplit(" ", 1)[0] if " " in cut[max_length // 2 :] else cut
        text = text.strip().strip(".").strip()
    while len(text.encode("utf-8")) > _MAX_NAME_BYTES:
        text = text[:-1].rstrip(" .")
    if not text or text.split(".", 1)[0].strip().lower() in _RESERVED:
        text = f"Untitled {text}".strip()
    return text


class VaultPaths:
    def __init__(self, root: Path, excluded: tuple[str, ...] | list[str] = PROTECTED_DIRS) -> None:
        self.root = root.resolve()
        self.excluded = tuple({*PROTECTED_DIRS, *excluded})

    def normalize(self, rel: str) -> PurePosixPath:
        """Validate a vault-relative path string and return it in POSIX form."""
        if not isinstance(rel, str) or not rel.strip():
            raise _reject("The path is empty.")
        if "\x00" in rel:
            raise _reject("The path contains a NUL byte.")
        candidate = rel.strip().replace("\\", "/")
        if candidate.startswith("/") or re.match(r"^[A-Za-z]:", candidate):
            raise _reject("Absolute paths are not accepted.")
        parts = [p for p in candidate.split("/") if p not in ("", ".")]
        if not parts:
            raise _reject("The path is empty.")
        if any(p == ".." for p in parts):
            raise _reject("Paths may not contain '..'.")
        return PurePosixPath(*parts)

    def is_excluded(self, rel: PurePosixPath | str) -> bool:
        """Configured folders (case-insensitive) and protected folders at any depth."""
        parts = tuple(_folded(p) for p in PurePosixPath(rel).parts)
        if any(p in _PROTECTED_FOLDED for p in parts):
            return True
        return bool(parts) and any(
            parts[: len(PurePosixPath(ex).parts)]
            == tuple(_folded(p) for p in PurePosixPath(ex).parts)
            for ex in self.excluded
        )

    def resolve(
        self, rel: str, *, for_write: bool = False, suffixes: tuple[str, ...] = (".md",)
    ) -> Path:
        """Map a relative path to an absolute path guaranteed to stay in the vault."""
        posix = self.normalize(rel)
        if suffixes and posix.suffix.lower() not in suffixes:
            raise _reject(f"Only {', '.join(suffixes)} files are handled (got '{posix.suffix}').")
        if self.is_excluded(posix):
            raise _reject(f"'{posix.parts[0]}' is a protected folder.")
        absolute = self.root.joinpath(*posix.parts)
        # Resolve the deepest existing ancestor: symlinks anywhere on the way
        # must still land inside the vault.
        probe = absolute
        while not os.path.lexists(probe) and probe != self.root:
            probe = probe.parent
        real = probe.resolve()
        if real != self.root and self.root not in real.parents:
            raise _reject("The path resolves outside the vault (symlink).")
        if real != self.root and self.is_excluded(real.relative_to(self.root).as_posix()):
            raise _reject("The path resolves into a protected folder (symlink).")
        if absolute.is_symlink():
            target = absolute.resolve()
            if self.root not in target.parents:
                raise _reject("The note is a symlink pointing outside the vault.")
            if self.is_excluded(target.relative_to(self.root).as_posix()):
                raise _reject("The note is a symlink into a protected folder.")
            if for_write:
                raise _reject("Refusing to write through a symlink.")
        return absolute

    def relative(self, absolute: Path) -> str:
        # Resolve the directory only: a note symlink keeps its own path (resolving it
        # would map two vault paths onto one and collide stems in the index).
        return (absolute.parent.resolve() / absolute.name).relative_to(self.root).as_posix()
