"""One codebase for Linux and Windows: only the platform-specific spots branch on the OS.

The Windows branches are exercised here through ``compat.IS_WINDOWS`` and fakes,
because this suite also runs on Linux; the POSIX branches are tested for real.
"""

from __future__ import annotations

import errno
import io
import logging
import os
import sys
import time
from pathlib import Path

import pytest

from video_knowledge_mcp import compat, procs
from video_knowledge_mcp.doctor import collect_checks
from video_knowledge_mcp.errors import ErrorCode, VideoKnowledgeError
from video_knowledge_mcp.logging_setup import configure_logging
from video_knowledge_mcp.settings import (
    Settings,
    default_cache_dir,
    default_config_dir,
    default_data_dir,
)
from video_knowledge_mcp.vault.filesystem import FcntlLock, MsvcrtLock

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX behaviour")


# ------------------------------------------------------------------ file lock
class FakeMsvcrt:
    """msvcrt.locking semantics: one byte at the current offset, per file."""

    LK_UNLCK, LK_NBLCK = 0, 2

    def __init__(self) -> None:
        self.holder: int | None = None
        self.calls: list[tuple[int, int, int, int]] = []

    def locking(self, fd: int, mode: int, nbytes: int) -> None:
        self.calls.append((fd, mode, nbytes, os.lseek(fd, 0, os.SEEK_CUR)))
        if mode == self.LK_NBLCK:
            if self.holder not in (None, fd):
                raise OSError(errno.EACCES, "locked")
            self.holder = fd
        elif mode == self.LK_UNLCK:
            self.holder = None


def _fds(tmp_path: Path) -> tuple[int, int]:
    path = tmp_path / "x.lock"
    return os.open(path, os.O_CREAT | os.O_RDWR), os.open(path, os.O_CREAT | os.O_RDWR)


def test_windows_lock_is_exclusive_and_always_locks_byte_zero(tmp_path: Path) -> None:
    fake = FakeMsvcrt()
    lock = MsvcrtLock(fake)
    first, second = _fds(tmp_path)
    try:
        os.write(first, b"moved the offset")
        assert lock.try_lock(first) is True
        assert lock.try_lock(second) is False
        lock.unlock(first)
        assert lock.try_lock(second) is True
        assert all(offset == 0 and nbytes == 1 for _, _, nbytes, offset in fake.calls)
    finally:
        os.close(first)
        os.close(second)


def test_windows_lock_raises_unexpected_errors(tmp_path: Path) -> None:
    class Broken(FakeMsvcrt):
        def locking(self, fd: int, mode: int, nbytes: int) -> None:
            raise OSError(errno.EBADF, "bad descriptor")

    first, second = _fds(tmp_path)
    try:
        with pytest.raises(OSError):
            MsvcrtLock(Broken()).try_lock(first)
    finally:
        os.close(first)
        os.close(second)


@posix_only
def test_posix_lock_is_exclusive_between_open_files(tmp_path: Path) -> None:
    import fcntl

    lock = FcntlLock(fcntl)
    first, second = _fds(tmp_path)
    try:
        assert lock.try_lock(first) is True
        assert lock.try_lock(second) is False
        lock.unlock(first)
        assert lock.try_lock(second) is True
    finally:
        os.close(first)
        os.close(second)


# ------------------------------------------------------------ child processes
class FakeProcess:
    pid = 4242
    returncode: int | None = None

    def __init__(self) -> None:
        self.killed = False

    def kill(self) -> None:
        self.killed = True


async def test_windows_spawns_without_a_console_and_kills_the_whole_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(compat, "IS_WINDOWS", True)
    assert procs.spawn_options() == {"creationflags": compat.CREATE_NO_WINDOW}
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

    class FakeKiller:
        returncode = 0

        async def wait(self) -> int:
            return 0

        def kill(self) -> None:
            pass

    async def fake_exec(*argv: str, **kwargs: object) -> FakeKiller:
        calls.append((argv, kwargs))
        return FakeKiller()

    monkeypatch.setattr(procs.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")
    process = FakeProcess()
    await procs._kill(process)  # type: ignore[arg-type]
    argv, kwargs = calls[0]
    assert argv[0] == str(Path("C:\\Windows") / "System32" / "taskkill.exe")
    assert argv[1:] == ("/PID", "4242", "/T", "/F")
    assert kwargs["creationflags"] == compat.CREATE_NO_WINDOW
    assert process.killed is False


@pytest.mark.parametrize("failure", ["missing", "nonzero"])
async def test_windows_kill_falls_back_to_kill_when_taskkill_fails(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    monkeypatch.setattr(compat, "IS_WINDOWS", True)

    class FakeKiller:
        returncode = 128

        async def wait(self) -> int:
            return 128

        def kill(self) -> None:
            pass

    async def fake_exec(*argv: str, **kwargs: object) -> FakeKiller:
        if failure == "missing":
            raise FileNotFoundError("taskkill")
        return FakeKiller()

    monkeypatch.setattr(procs.asyncio, "create_subprocess_exec", fake_exec)
    process = FakeProcess()
    await procs._kill(process)  # type: ignore[arg-type]
    assert process.killed is True


def test_posix_spawn_options_start_a_new_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compat, "IS_WINDOWS", False)
    assert procs.spawn_options() == {"start_new_session": True}


@posix_only
async def test_posix_timeout_kills_the_child_promptly() -> None:
    started = time.monotonic()
    with pytest.raises(VideoKnowledgeError) as exc:
        await procs.run_command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=0.5,
            stage=procs.Stage.TRANSCRIPTION,
        )
    assert exc.value.code == ErrorCode.TIMEOUT
    assert time.monotonic() - started < 10


# ----------------------------------------------------------------- binaries
def _executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@posix_only
def test_configured_binary_paths_expand_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    tool = _executable(tmp_path / "bin" / "tool")
    assert procs.which("~/bin/tool") == str(tool)
    assert procs.which(str(tool)) == str(tool)
    (tmp_path / "bin" / "plain").write_text("x", encoding="utf-8")
    assert procs.which(str(tmp_path / "bin" / "plain")) is None
    assert procs.which(str(tmp_path / "bin")) is None


def test_windows_binary_paths_go_through_shutil_which(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """shutil.which applies PATHEXT, so 'whisper-cli' finds 'whisper-cli.exe'."""
    monkeypatch.setattr(compat, "IS_WINDOWS", True)
    seen: list[str] = []
    monkeypatch.setattr(procs.shutil, "which", lambda cmd: seen.append(cmd) or cmd)
    # Compared as Paths: on a real Windows host Path() turns "/" into "\\".
    for configured in ("C:\\tools\\whisper-cli", "C:/tools/whisper-cli"):
        assert Path(procs.which(configured) or "") == Path(configured)
    assert procs.which("yt-dlp") == "yt-dlp"
    assert [Path(cmd) for cmd in seen[:2]] == [
        Path("C:\\tools\\whisper-cli"),
        Path("C:/tools/whisper-cli"),
    ]
    assert seen[2] == "yt-dlp"


# ------------------------------------------------------------ default folders
def test_windows_default_folders_use_appdata(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(compat, "IS_WINDOWS", True)
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert default_config_dir() == tmp_path / "Roaming" / "video-knowledge-mcp"
    assert default_data_dir() == tmp_path / "Local" / "video-knowledge-mcp" / "data"
    assert default_cache_dir() == tmp_path / "Local" / "video-knowledge-mcp" / "cache"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert default_config_dir() == tmp_path / "xdg" / "video-knowledge-mcp"


def test_posix_default_folders_are_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(compat, "IS_WINDOWS", False)
    for var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Path.home() on a Windows host
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert default_config_dir() == tmp_path / ".config" / "video-knowledge-mcp"
    assert default_data_dir() == tmp_path / ".local" / "share" / "video-knowledge-mcp"
    assert default_cache_dir() == tmp_path / ".cache" / "video-knowledge-mcp"


def test_missing_vault_message_names_the_real_config_folder() -> None:
    with pytest.raises(VideoKnowledgeError) as exc:
        Settings().require_vault()
    assert str(default_config_dir() / ".env") in (exc.value.recovery or "")


# -------------------------------------------------------------------- doctor
@posix_only
@pytest.mark.parametrize(("windows", "level"), [(True, "ok"), (False, "warn")])
async def test_doctor_checks_env_permissions_only_on_posix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, settings: Settings, windows: bool, level: str
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=x\n", encoding="utf-8")
    env_file.chmod(0o644)
    monkeypatch.setenv("VIDEO_KNOWLEDGE_ENV_FILE", str(env_file))
    monkeypatch.setattr(compat, "IS_WINDOWS", windows)
    # doctor also runs real tools; Windows creation flags cannot be used on POSIX.
    monkeypatch.setattr(procs, "spawn_options", lambda: {"start_new_session": True})
    checks = {c.name: c for c in await collect_checks(settings)}
    assert checks[".env"].level == level


# ------------------------------------------------------------------- logging
def test_logging_survives_a_non_utf8_console(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stderr", console)
    root = logging.getLogger()
    saved, saved_level = list(root.handlers), root.level
    errors: list[object] = []
    monkeypatch.setattr(logging.Handler, "handleError", lambda self, record: errors.append(record))
    try:
        configure_logging("INFO")
        logging.getLogger("test").warning("vídeo 🎬 listo")
        console.flush()
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved:
            root.addHandler(handler)
        root.setLevel(saved_level)
    assert errors == []
    assert "vídeo \\U0001f3ac listo" in raw.getvalue().decode("cp1252")
