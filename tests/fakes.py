"""Test doubles: fake executables that record argv and replay fixtures."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path


def make_fake_binary(directory: Path, name: str, script_body: str) -> Path:
    """Create an executable Python script named ``name`` in ``directory``.

    Windows ignores shebangs, so there a ``name.cmd`` launcher sits next to the
    script: ``shutil.which`` (PATHEXT) resolves ``name`` to it. The returned path
    is still the script, so tests can read or edit it.
    """
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(f"#!{sys.executable}\n{script_body}", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if os.name == "nt":
        # %~dpn0: the launcher's own path without ".cmd", i.e. the script.
        launcher = f'@"{sys.executable}" "%~dpn0" %*\r\n'
        (directory / f"{name}.cmd").write_text(launcher, encoding="utf-8")
    return path


def fake_script_for(program: str) -> Path | None:
    """The script behind a Windows ``.cmd`` launcher made by ``make_fake_binary``.

    Tests run it as ``python script`` (see conftest) instead of through the
    launcher: Windows starts a ``.cmd`` via cmd.exe, which would parse arguments
    such as ``best[height<=480]`` as a redirection.
    """
    launcher = Path(program)
    if launcher.suffix.lower() != ".cmd":
        return None
    script = launcher.with_suffix("")
    if not script.is_file():
        return None
    with script.open(encoding="utf-8") as handle:
        is_fake = handle.readline().rstrip("\n") == f"#!{sys.executable}"
    return script if is_fake else None


def fake_ytdlp(
    directory: Path,
    info: dict | None,
    *,
    stderr: str = "",
    returncode: int = 0,
    captions: dict[str, str] | None = None,
    audio_bytes: bytes | None = None,
) -> Path:
    """A yt-dlp stand-in.

    - ``-J``/``--dump-single-json``: prints ``info``.
    - ``--write-subs``/``--write-auto-subs``: writes ``captions[ext]`` next to ``-o``.
    - otherwise (audio): writes ``audio_bytes`` to ``source.m4a`` and prints its path.
    Every invocation appends its argv to ``argv.log``.
    """
    payload = {
        "info": info,
        "stderr": stderr,
        "returncode": returncode,
        "captions": captions or {},
        "audio": (audio_bytes or b"").hex(),
        "log": str(directory / "argv.log"),
    }
    body = f"""
import json, sys, pathlib
cfg = json.loads({json.dumps(json.dumps(payload))})
argv = sys.argv[1:]
with open(cfg["log"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\\n")
if cfg["stderr"]:
    sys.stderr.write(cfg["stderr"])
if cfg["returncode"]:
    sys.exit(cfg["returncode"])
def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None
if "--dump-single-json" in argv or "-J" in argv:
    print(json.dumps(cfg["info"]))
elif "--write-subs" in argv or "--write-auto-subs" in argv:
    template = pathlib.Path(opt("-o"))
    lang = opt("--sub-langs")
    for ext, text in cfg["captions"].items():
        (template.parent / f"captions.{{lang}}.{{ext}}").write_text(text, encoding="utf-8")
        break
else:
    template = pathlib.Path(opt("-o"))
    out = template.parent / "source.m4a"
    out.write_bytes(bytes.fromhex(cfg["audio"]) or b"fake")
    print(out)
"""
    return make_fake_binary(directory, "yt-dlp", body)


def read_argv_log(directory: Path) -> list[list[str]]:
    log = directory / "argv.log"
    if not log.exists():
        return []
    lines = log.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def fake_defuddle(
    directory: Path, payload: dict | str, *, returncode: int = 0, stderr: str = ""
) -> Path:
    text = payload if isinstance(payload, str) else json.dumps(payload)
    body = f"""
import sys, json
open({str(directory / "stdin.html")!r}, "wb").write(sys.stdin.buffer.read())
open({str(directory / "argv.json")!r}, "w").write(json.dumps(sys.argv[1:]))
sys.stderr.write({stderr!r})
sys.stdout.write({text!r})
sys.exit({returncode})
"""
    return make_fake_binary(directory, "defuddle", body)
