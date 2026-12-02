"""Helpers shared by MCP tool modules."""

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from ..container import AppContainer
from ..errors import ErrorCode, Stage, VideoKnowledgeError

logger = logging.getLogger("video_knowledge_mcp.tools")


def container(ctx: Context) -> AppContainer:
    return ctx.request_context.lifespan_context  # type: ignore[no-any-return]


def tool_errors[**P, R](func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Convert domain errors into structured ``ToolError`` payloads.

    Unexpected exceptions are logged with their traceback on stderr and reported
    to the model as a generic ``internal_error`` without internals.
    """

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await func(*args, **kwargs)
        except VideoKnowledgeError as exc:
            logger.info("tool %s failed: %s", func.__name__, exc)
            raise ToolError(exc.to_json()) from exc
        except ToolError:
            raise
        except Exception as exc:
            logger.exception("tool %s crashed", func.__name__)
            error = VideoKnowledgeError(
                ErrorCode.INTERNAL_ERROR,
                "Unexpected internal error. Details were written to the server log.",
                recovery="Run `video-knowledge-mcp doctor`; retry if the problem was transient.",
                stage=Stage.INTERNAL,
            )
            raise ToolError(error.to_json()) from exc

    return wrapper


def compact(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if v not in (None, [], {}, "")}
