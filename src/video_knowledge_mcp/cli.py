"""Command line entry point.

``video-knowledge-mcp``            run the MCP server on stdio (what clients launch)
``video-knowledge-mcp doctor``     check dependencies, configuration and providers
``video-knowledge-mcp init-vault`` create the configured folders and the Base dashboard
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from . import __version__
from .errors import VideoKnowledgeError
from .logging_setup import configure_logging, redaction_filter
from .procs import register_secret_env
from .settings import load_settings


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="video-knowledge-mcp", description=__doc__.split("\n")[0])
    parser.add_argument(
        "--config",
        help="Path to config.toml (default: $VIDEO_KNOWLEDGE_CONFIG or "
        "~/.config/video-knowledge-mcp/config.toml)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("serve", help="Run the MCP server on stdio (default).")
    doctor = sub.add_parser("doctor", help="Check dependencies, configuration and providers.")
    doctor.add_argument("--json", action="store_true", help="Machine-readable output.")
    sub.add_parser("init-vault", help="Create configured vault folders and the Base dashboard.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        settings = load_settings(args.config)
    except VideoKnowledgeError as exc:
        print(f"configuration error: {exc.message}", file=sys.stderr)
        return 2
    configure_logging(settings.app.log_level)
    gemini_key = settings.secret(settings.providers.gemini.api_key_env)
    redaction_filter().add_secret(gemini_key)
    register_secret_env(settings.providers.gemini.api_key_env)

    command = args.command or "serve"
    if command == "serve":
        from .server import build_server

        build_server(settings).run("stdio")
        return 0
    if command == "doctor":
        from .doctor import run_doctor

        return asyncio.run(run_doctor(settings, as_json=args.json))
    if command == "init-vault":
        from .doctor import init_vault

        return init_vault(settings)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
