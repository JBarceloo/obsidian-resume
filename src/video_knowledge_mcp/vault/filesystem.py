"""Filesystem vault adapter: safe reads, no-clobber creates, guarded updates.

Writes are atomic (temporary file in the same directory, fsync, then
``os.link`` for creates or ``os.replace`` for updates) and serialized per path
with an in-process lock plus a lock file outside the vault (``fcntl.flock`` on
POSIX, ``msvcrt.locking`` on Windows), so two MCP servers (e.g. Claude Code and
Antigravity) never interleave edits.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import os
import tempfile
import unicodedata
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .. import compat
from ..errors import ErrorCode, Stage, VideoKnowledgeError
from . import frontmatter
from .paths import VaultPaths


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class FcntlLock:
    """POSIX advisory lock on a whole lock file."""

    def __init__(self, fcntl: Any) -> None:
        self._fcntl = fcntl

    def try_lock(self, fd: int) -> bool:
        try:
            self._fcntl.flock(fd, self._fcntl.LOCK_EX | self._fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EAGAIN, errno.EACCES):
                raise
            return False
        return True

    def unlock(self, fd: int) -> None:
        self._fcntl.flock(fd, self._fcntl.LOCK_UN)


class MsvcrtLock:
    """Windows lock on the first byte of a lock file (``msvcrt.locking``)."""

    _BUSY = (errno.EACCES, errno.EDEADLK)

    def __init__(self, msvcrt: Any) -> None:
        self._msvcrt = msvcrt

    def try_lock(self, fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)  # msvcrt locks from the current offset
        try:
            self._msvcrt.locking(fd, self._msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if exc.errno not in self._BUSY:
                raise
            return False
        return True

    def unlock(self, fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        self._msvcrt.locking(fd, self._msvcrt.LK_UNLCK, 1)


def _file_lock() -> FcntlLock | MsvcrtLock:
    if compat.IS_WINDOWS:
        import msvcrt

        return MsvcrtLock(msvcrt)
    import fcntl

    return FcntlLock(fcntl)


@dataclass(frozen=True)
class Note:
    path: str
    text: str
    properties: dict[str, Any] = field(default_factory=dict)
    body: str = ""
    frontmatter_valid: bool = True
    mtime: float = 0.0

    @property
    def sha256(self) -> str:
        return sha256_text(self.text)

    @property
    def stem(self) -> str:
        return self.path.rsplit("/", 1)[-1].removesuffix(".md")


class VaultAdapter(Protocol):
    """Port used by the services. A future Obsidian-plugin adapter implements it too."""

    def read_note(self, rel: str) -> Note: ...
    def exists(self, rel: str) -> bool: ...
    def iter_note_paths(self) -> Iterator[str]: ...
    async def create_note(self, rel: str, content: str) -> str: ...
    async def replace_note(self, rel: str, content: str, *, expected_sha256: str) -> str: ...
    async def delete_created_note(self, rel: str, *, expected_sha256: str) -> None: ...


class FilesystemVault:
    def __init__(self, root: Path, lock_dir: Path, excluded: list[str] | None = None) -> None:
        if not root.is_dir():
            raise VideoKnowledgeError(
                ErrorCode.VAULT_NOT_CONFIGURED,
                "The vault directory does not exist.",
                stage=Stage.CONFIGURATION,
            )
        self.paths = VaultPaths(root, tuple(excluded or ()))
        lock_real = lock_dir.resolve()
        if lock_real == self.paths.root or self.paths.root in lock_real.parents:
            raise VideoKnowledgeError(
                ErrorCode.VAULT_NOT_CONFIGURED,
                "The state directory must be outside the vault.",
                recovery="Move [storage].state_db outside the vault.",
                stage=Stage.CONFIGURATION,
            )
        self._lock_dir = lock_dir
        self._lock_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def root(self) -> Path:
        return self.paths.root

    # ------------------------------------------------------------------ read
    def exists(self, rel: str) -> bool:
        try:
            return self.paths.resolve(rel).is_file()
        except VideoKnowledgeError:
            return False

    def read_note(self, rel: str, *, suffixes: tuple[str, ...] = (".md",)) -> Note:
        absolute = self.paths.resolve(rel, suffixes=suffixes)
        if not absolute.is_file():
            raise VideoKnowledgeError(
                ErrorCode.NOTE_NOT_FOUND,
                f"Note not found: {rel}",
                recovery="Use search_vault to find the exact path.",
                stage=Stage.KNOWLEDGE,
            )
        # Decode the raw bytes: universal-newline reads would turn CRLF into LF and
        # make every later CRLF-preserving edit (and its hash) disagree with the disk.
        text = absolute.read_bytes().decode("utf-8", errors="replace")
        try:
            properties, body, _ = frontmatter.split(text)
            valid = True
        except frontmatter.FrontmatterError:
            properties, body, valid = {}, text, False
        return Note(
            path=self.paths.relative(absolute),
            text=text,
            properties=properties,
            body=body,
            frontmatter_valid=valid,
            mtime=absolute.stat().st_mtime,
        )

    def iter_note_paths(self) -> Iterator[str]:
        root = self.root
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel_dir = Path(dirpath).relative_to(root).as_posix()
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".")
                and not self.paths.is_excluded(f"{rel_dir}/{d}" if rel_dir != "." else d)
            )
            for name in sorted(filenames):
                if not name.endswith(".md"):
                    continue
                full = Path(dirpath) / name
                rel = full.relative_to(root).as_posix()
                if full.is_symlink() and not self._safe_symlink(full):
                    continue
                yield rel

    def _safe_symlink(self, link: Path) -> bool:
        """A note symlink is listed only if it resolves to a file inside the vault."""
        try:
            target = link.resolve()
            if not target.is_file() or self.root not in target.parents:
                return False
            return not self.paths.is_excluded(target.relative_to(self.root).as_posix())
        except (OSError, RuntimeError, ValueError):  # ELOOP, permissions, odd paths
            return False

    # ----------------------------------------------------------------- write
    @contextlib.asynccontextmanager
    async def lock(self, rel: str) -> AsyncIterator[None]:
        # Folded so that case-variants of one path serialize on case-insensitive volumes.
        key = unicodedata.normalize("NFC", self.paths.normalize(rel).as_posix()).casefold()
        local = self._locks.setdefault(key, asyncio.Lock())
        async with local:
            lock_path = self._lock_dir / (hashlib.sha1(key.encode()).hexdigest() + ".lock")  # noqa: S324
            file_lock = _file_lock()
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            locked = False
            try:
                for _ in range(200):
                    if file_lock.try_lock(fd):
                        locked = True
                        break
                    await asyncio.sleep(0.05)
                else:
                    raise VideoKnowledgeError(
                        ErrorCode.CONFLICT,
                        f"Another process keeps {rel} locked.",
                        stage=Stage.WRITING,
                        retryable=True,
                    )
                yield
            finally:
                if locked:
                    with contextlib.suppress(OSError):
                        file_lock.unlock(fd)
                os.close(fd)

    def _temp_file(self, directory: Path, content: str) -> Path:
        fd, name = tempfile.mkstemp(prefix=".vk-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(name)
            raise
        return Path(name)

    async def create_note(
        self, rel: str, content: str, *, suffixes: tuple[str, ...] = (".md",)
    ) -> str:
        """Create a new note; never overwrites (``note_exists`` if the path is taken)."""
        absolute = self.paths.resolve(rel, for_write=True, suffixes=suffixes)
        async with self.lock(rel):
            absolute.parent.mkdir(parents=True, exist_ok=True)
            # Re-check the parent after mkdir: a symlinked folder could escape.
            self.paths.resolve(rel, for_write=True, suffixes=suffixes)
            temp = self._temp_file(absolute.parent, content)
            try:
                os.link(temp, absolute)  # atomic, fails if the target exists
            except FileExistsError as exc:
                raise VideoKnowledgeError(
                    ErrorCode.NOTE_EXISTS,
                    f"A note already exists at {rel}.",
                    recovery="Read it with get_note; existing notes are never overwritten.",
                    stage=Stage.WRITING,
                ) from exc
            finally:
                with contextlib.suppress(OSError):
                    temp.unlink()
        return self.paths.relative(absolute)

    async def replace_note(
        self,
        rel: str,
        content: str,
        *,
        expected_sha256: str,
        suffixes: tuple[str, ...] = (".md",),
    ) -> str:
        """Atomically replace a note only if it still has ``expected_sha256``."""
        absolute = self.paths.resolve(rel, for_write=True, suffixes=suffixes)
        async with self.lock(rel):
            if not absolute.is_file():
                raise VideoKnowledgeError(
                    ErrorCode.NOTE_NOT_FOUND, f"Note not found: {rel}", stage=Stage.WRITING
                )
            raw = absolute.read_bytes()
            try:
                current = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise VideoKnowledgeError(
                    ErrorCode.VALIDATION_ERROR,
                    f"{rel} is not valid UTF-8; refusing to rewrite it (that would corrupt it).",
                    recovery="Re-save the note as UTF-8 in Obsidian, then retry.",
                    stage=Stage.WRITING,
                ) from exc
            if sha256_text(current) != expected_sha256:
                raise VideoKnowledgeError(
                    ErrorCode.CONFLICT,
                    f"{rel} changed since it was read; nothing was written.",
                    recovery="Read the note again and retry.",
                    stage=Stage.WRITING,
                    retryable=True,
                )
            mode = absolute.stat().st_mode & 0o777
            temp = self._temp_file(absolute.parent, content)
            try:
                os.chmod(temp, mode)
                os.replace(temp, absolute)
            except BaseException:
                with contextlib.suppress(OSError):
                    temp.unlink()
                raise
        return self.paths.relative(absolute)

    async def delete_created_note(self, rel: str, *, expected_sha256: str) -> None:
        """Roll back a note this process just created (only if still untouched)."""
        absolute = self.paths.resolve(rel, for_write=True)
        async with self.lock(rel):
            if absolute.is_file():
                current = absolute.read_bytes().decode("utf-8", errors="replace")
                if sha256_text(current) == expected_sha256:
                    absolute.unlink()
