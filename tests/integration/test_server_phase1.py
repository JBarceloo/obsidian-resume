import json
from pathlib import Path

from mcp.client import Client

from video_knowledge_mcp.server import build_server
from video_knowledge_mcp.settings import Settings

from ..conftest import load_fixture_json
from ..fakes import fake_ytdlp


async def test_tools_are_listed_with_schemas(settings: Settings) -> None:
    async with Client(build_server(settings)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        assert {"inspect_video", "get_video_metadata"} <= set(tools)
        schema = tools["inspect_video"].input_schema
        assert schema["required"] == ["url"]
        assert client.instructions and "inspect_video" in client.instructions


async def test_inspect_video_returns_structured_result(settings: Settings, tmp_path: Path) -> None:
    settings.extractor.binary = str(
        fake_ytdlp(tmp_path / "bin", load_fixture_json("ytdlp_youtube.json"))
    )
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("inspect_video", {"url": "https://youtu.be/dQw4w9WgXcQ"})
        assert not result.is_error
        data = result.structured_content
        assert data["platform"] == "youtube"
        assert data["selected_caption"]["language"] == "en"
        assert data["within_limits"] is True
        assert data["next_step"].startswith("Call start_transcription")


async def test_invalid_url_returns_structured_error(settings: Settings) -> None:
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("inspect_video", {"url": "http://127.0.0.1/x"})
        assert result.is_error
        text = result.content[0].text
        payload = json.loads(text[text.index("{") :])
        assert payload["error"]["code"] == "domain_not_allowed"
        assert payload["error"]["stage"] == "input"
        assert "recovery" in payload["error"]
