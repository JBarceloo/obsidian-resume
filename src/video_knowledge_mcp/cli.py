"""Command line entry point.

``video-knowledge-mcp``            run the MCP server on stdio (what clients launch)
``video-knowledge-mcp doctor``     check dependencies, configuration and providers
``video-knowledge-mcp init-vault`` create the configured folders and the Base dashboard
``video-knowledge-mcp link-topics`` link the topics of existing notes to topic hubs
``video-knowledge-mcp upgrade-bases`` make the dashboard and topic hubs list web articles
                                      and syntheses
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from . import __version__
from .errors import VideoKnowledgeError
from .logging_setup import configure_logging, redaction_filter
from .procs import register_secret_env
from .settings import Settings, load_settings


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
    link = sub.add_parser(
        "link-topics",
        help="Link the topics of existing articles and concepts to topic hubs (one-off).",
    )
    link.add_argument(
        "--dry-run", action="store_true", help="Show what would change; write nothing."
    )
    bases = sub.add_parser(
        "upgrade-bases",
        help="Make the existing dashboard and topic hubs list web articles and syntheses "
        "(one-off). Only the generated type filter is rewritten and a Síntesis section is "
        "appended to hubs; customized files are skipped.",
    )
    bases.add_argument(
        "--dry-run", action="store_true", help="Show what would change; write nothing."
    )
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
    if command == "link-topics":
        return asyncio.run(_link_topics(settings, dry_run=args.dry_run))
    if command == "upgrade-bases":
        return asyncio.run(_upgrade_bases(settings, dry_run=args.dry_run))
    return 1


async def _link_topics(settings: Settings, *, dry_run: bool) -> int:
    from .container import AppContainer
    from .knowledge.migrate import link_topics

    app = AppContainer(settings)
    await app.startup()
    try:
        report = await link_topics(app, dry_run=dry_run)
    finally:
        await app.shutdown()
    verb = "would change" if dry_run else "changed"
    print(f"{verb} {len(report.changed)} note(s):")
    for path in report.changed:
        print(f"  {path}")
    hub_verb = "would create" if dry_run else "created"
    print(f"{hub_verb} {len(report.hubs)} topic hub(s): {', '.join(report.hubs) or '-'}")
    for line in report.skipped:
        print(f"skipped {line}")
    for line in report.warnings:
        print(f"warning: {line}")
    return 1 if report.skipped else 0


async def _upgrade_bases(settings: Settings, *, dry_run: bool) -> int:
    from .container import AppContainer
    from .knowledge.migrate import upgrade_bases

    app = AppContainer(settings)
    await app.startup()
    try:
        report = await upgrade_bases(app, dry_run=dry_run)
    finally:
        await app.shutdown()
    for path, status in report.results.items():
        print(f"{path}: {status}")
    done = len(report.paths("would upgrade" if dry_run else "upgraded"))
    print(f"{'would upgrade' if dry_run else 'upgraded'} {done} of {len(report.results)} file(s)")
    return 1 if report.has_problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
