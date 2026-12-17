"""Safe subprocess execution: argv lists only, never a shell, always a timeout."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import compat
from .errors import ErrorCode, Stage, VideoKnowledgeError

logger = logging.getLogger(__name__)

_MAX_CAPTURE_BYTES = 64 * 1024 * 1024


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def stdout_text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")

    def stderr_tail(self, lines: int = 8) -> str:
        return "\n".join(self.stderr_text.strip().splitlines()[-lines:])


def which(binary: str) -> str | None:
    """Resolve a binary from a path (``~`` expanded) or from PATH.

    On Windows both separators count as a path, and ``shutil.which`` applies
    PATHEXT, so a configured ``whisper-cli`` also finds ``whisper-cli.exe``.
    """
    separators = ("/", "\\") if compat.IS_WINDOWS else (os.sep,)
    if any(sep in binary for sep in separators):
        path = Path(binary).expanduser()
        if compat.IS_WINDOWS:
            return shutil.which(str(path))
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    return shutil.which(binary)


_SECRET_MARKERS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "BEARER",
    "COOKIE",
    "_PAT",
    "SESSION",
)
_SAFE_ENV_NAMES = frozenset({"DBUS_SESSION_BUS_ADDRESS"})
_EXTRA_SECRET_NAMES: set[str] = set()


def _is_secret_name(name: str) -> bool:
    upper = name.upper()
    if upper in _SAFE_ENV_NAMES:
        return False
    return any(marker in upper for marker in _SECRET_MARKERS)


def register_secret_env(name: str) -> None:
    """Never pass this variable (e.g. a custom ``api_key_env``) to child processes."""
    _EXTRA_SECRET_NAMES.add(name.upper())


def child_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for child processes, without provider secrets."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not _is_secret_name(key) and key.upper() not in _EXTRA_SECRET_NAMES
    }
    env.setdefault("LC_ALL", "C.UTF-8")
    if extra:
        env.update(extra)
    return env


async def run_command(
    argv: Sequence[str],
    *,
    timeout: float,
    stage: Stage,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    input: bytes | None = None,
) -> CommandResult:
    """Run ``argv`` without a shell. Kills the process group on timeout.

    ``input`` is fed to the child's stdin; without it stdin is /dev/null.
    """
    if not argv:
        raise ValueError("empty argv")
    resolved = which(argv[0])
    if resolved is None:
        raise VideoKnowledgeError(
            ErrorCode.DEPENDENCY_MISSING,
            f"Required executable not found: {argv[0]}",
            recovery="Install it or set its absolute path in config.toml, then run "
            "`video-knowledge-mcp doctor`.",
            stage=Stage.CONFIGURATION,
        )
    logger.debug("exec %s (%d args)", Path(resolved).name, len(argv) - 1)
    process = await asyncio.create_subprocess_exec(
        resolved,
        *argv[1:],
        stdin=asyncio.subprocess.DEVNULL if input is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
        env=dict(env) if env is not None else child_env(),
        limit=_MAX_CAPTURE_BYTES,
        **spawn_options(),
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(input), timeout=timeout)
    except TimeoutError as exc:
        await _kill(process)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(process.wait(), timeout=5)
        raise VideoKnowledgeError(
            ErrorCode.TIMEOUT,
            f"{Path(resolved).name} did not finish within {int(timeout)} s.",
            recovery="Retry later or raise the timeout in config.toml.",
            stage=stage,
            retryable=True,
        ) from exc
    except asyncio.CancelledError:
        with contextlib.suppress(Exception):
            await _kill(process)
            await asyncio.wait_for(process.wait(), timeout=5)
        raise
    return CommandResult(process.returncode or 0, stdout or b"", stderr or b"")


def _taskkill() -> str:
    """Absolute path, so a taskkill.exe planted in the working directory is never run."""
    root = os.environ.get("SYSTEMROOT") or "C:\\Windows"
    return str(Path(root) / "System32" / "taskkill.exe")


def spawn_options() -> dict[str, object]:
    """Own process group on POSIX (killed as a whole); no console window on Windows."""
    if compat.IS_WINDOWS:
        return {"creationflags": compat.CREATE_NO_WINDOW}
    return {"start_new_session": True}


async def _kill(process: asyncio.subprocess.Process) -> None:
    """Kill the child and everything it started (yt-dlp runs ffmpeg, for example)."""
    if process.returncode is not None:
        return
    if compat.IS_WINDOWS:
        try:
            killer = await asyncio.create_subprocess_exec(
                _taskkill(),
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                creationflags=compat.CREATE_NO_WINDOW,
            )
            try:
                await asyncio.wait_for(killer.wait(), timeout=10)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    killer.kill()
            if killer.returncode == 0:
                return
        except (OSError, subprocess.SubprocessError):
            pass
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()
        return
    try:
        os.killpg(process.pid, 9)
    except ProcessLookupError:
        return
    except (PermissionError, OSError):
        with contextlib.suppress(ProcessLookupError, OSError):
            process.kill()
