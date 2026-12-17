"""`video-knowledge-mcp doctor` and `init-vault` commands."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from . import compat
from .errors import Stage, VideoKnowledgeError
from .procs import child_env, run_command, which
from .settings import Settings, default_config_dir

Level = Literal["ok", "warn", "fail"]


@dataclass
class Check:
    name: str
    level: Level
    detail: str


async def _version(
    binary: str,
    *args: str,
    env: dict[str, str] | None = None,
    ok_codes: tuple[int, ...] = (0,),
) -> str | None:
    if which(binary) is None:
        return None
    try:
        result = await run_command(
            [binary, *args], timeout=20, stage=Stage.CONFIGURATION, env=env
        )
    except VideoKnowledgeError:
        return None
    if result.returncode not in ok_codes:
        return None
    text = (result.stdout_text or result.stderr_text).strip().splitlines()
    return text[0][:120] if text else "unknown version"


async def collect_checks(settings: Settings) -> list[Check]:
    checks: list[Check] = []
    add = checks.append

    config = settings.config_path
    add(
        Check(
            "config",
            "ok" if config else "warn",
            str(config) if config else "no config.toml found; using defaults",
        )
    )

    vault = settings.vault.path
    if vault is None:
        add(Check("vault", "fail", "vault path is not set (VIDEO_KNOWLEDGE_VAULT_PATH in .env)"))
    elif not vault.is_dir():
        add(Check("vault", "fail", f"{vault} does not exist"))
    elif not os.access(vault, os.W_OK):
        add(Check("vault", "fail", f"{vault} is not writable"))
    else:
        notes = sum(1 for _ in vault.rglob("*.md"))
        add(Check("vault", "ok", f"{vault} ({notes} notes)"))

    for name, binary, args in (
        ("yt-dlp", settings.extractor.binary, ("--version",)),
        ("ffmpeg", settings.media.ffmpeg_binary, ("-version",)),
        ("ffprobe", settings.media.ffprobe_binary, ("-version",)),
    ):
        version = await _version(binary, *args)
        add(Check(name, "ok" if version else "fail", version or f"'{binary}' not found"))

    runtimes = []
    for entry in settings.extractor.js_runtimes:
        runtime, _, path = entry.partition(":")
        found = which(path) if path else which(runtime)
        runtimes.append(f"{runtime}={'found' if found else 'missing'}")
    has_runtime = any(r.endswith("found") for r in runtimes)
    add(
        Check(
            "js-runtime",
            "ok" if has_runtime else "fail",
            ", ".join(runtimes) + ("" if has_runtime else " (YouTube extraction needs one)"),
        )
    )

    web = settings.web
    if not web.enabled:
        add(Check("defuddle", "ok", "web articles are disabled ([web] enabled = false)"))
    else:
        defuddle_env = child_env()
        node = which(web.node_binary)
        if node:
            defuddle_env["PATH"] = (
                str(Path(node).parent) + os.pathsep + defuddle_env.get("PATH", "")
            )
        version = await _version(web.defuddle_binary, "--version", env=defuddle_env)
        if version:
            add(Check("defuddle", "ok", f"{which(web.defuddle_binary)} ({version})"))
        else:
            add(
                Check(
                    "defuddle",
                    "warn",
                    "web articles unavailable: npm install -g defuddle, "
                    "or set [web] defuddle_binary",
                )
            )
        pdf_version = await _version(web.pdftotext_binary, "-v", ok_codes=(0, 99))
        if pdf_version:
            add(Check("pdftotext", "ok", f"{which(web.pdftotext_binary)} ({pdf_version})"))
        else:
            add(
                Check(
                    "pdftotext",
                    "warn",
                    "PDFs unavailable: install poppler (pdftotext, pdfinfo), "
                    "or set [web] pdftotext_binary",
                )
            )

    for label, directory in (
        ("state-dir", settings.storage.state_db.parent),
        ("temp-dir", settings.storage.temp_dir),
    ):
        try:
            directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            writable = os.access(directory, os.W_OK)
        except OSError:
            writable = False
        inside_vault = vault is not None and _is_within(directory, vault)
        level: Level = "fail" if (not writable or inside_vault) else "ok"
        detail = str(directory) + (" (inside the vault!)" if inside_vault else "")
        add(Check(label, level, detail))

    env_file = Path(
        os.environ.get("VIDEO_KNOWLEDGE_ENV_FILE") or default_config_dir() / ".env"
    ).expanduser()
    if env_file.is_file():
        # POSIX permission bits mean nothing on Windows (access is set by ACLs).
        mode = env_file.stat().st_mode
        loose = not compat.IS_WINDOWS and bool(mode & (stat.S_IRWXG | stat.S_IRWXO))
        add(
            Check(
                ".env",
                "warn" if loose else "ok",
                f"{env_file}" + (" is readable by others: chmod 600" if loose else ""),
            )
        )

    from .transcription.factory import provider_statuses

    statuses = provider_statuses(settings)
    for status in statuses:
        level = "ok" if status.available else ("warn" if status.optional else "fail")
        add(Check(f"provider:{status.name}", level, status.detail))
    audio = [s.name for s in statuses if s.available and s.name in AUDIO_PROVIDERS]
    add(
        Check(
            "audio-transcription",
            "ok" if audio else "warn",
            ", ".join(audio)
            if audio
            else "no audio provider available: only videos with captions can be processed "
            "(set GEMINI_API_KEY or enable [providers.whisper_cpp])",
        )
    )
    return checks


AUDIO_PROVIDERS = ("gemini", "whisper_cpp")


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    return True


async def run_doctor(settings: Settings, *, as_json: bool = False) -> int:
    checks = await collect_checks(settings)
    if as_json:
        print(json.dumps([asdict(c) for c in checks], ensure_ascii=False, indent=2))
    else:
        marks = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
        for check in checks:
            print(f"[{marks[check.level]}] {check.name:<22} {check.detail}")
    return 1 if any(c.level == "fail" for c in checks) else 0


def init_vault(settings: Settings) -> int:
    from .vault.dashboard import ensure_dashboard

    vault = settings.require_vault()
    created: list[str] = []
    for rel in (
        settings.vault.articles_dir,
        settings.vault.transcripts_dir,
        settings.vault.web_sources_dir,
        settings.vault.syntheses_dir,
        f"{settings.vault.knowledge_dir}/{settings.vault.default_concept_folder}",
        settings.vault.topics_dir,
        settings.vault.dashboards_dir,
    ):
        target = vault / rel
        if not target.exists():
            target.mkdir(parents=True)
            created.append(rel)
    dashboard = ensure_dashboard(settings)
    for rel in created:
        print(f"created folder: {rel}")
    print(f"dashboard: {dashboard}" if dashboard else "dashboard: already present (left untouched)")
    return 0
