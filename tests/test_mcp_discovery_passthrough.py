"""Check Mcp discovery passthrough regression."""
from __future__ import annotations

import asyncio
import base64
import os
import socket
import subprocess
import sys
import time
from pathlib import Path


from mcp import ClientSession

from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[1]


def _run_fixture_server() -> None:
    """Run fixture server."""
    sys.path.insert(0, str(ROOT / "mcp-server"))
    import server
    from mcp.types import ImageContent, TextContent

    def structured() -> dict[str, int]:
        """Structured."""
        return {"value": 42}

    def image():
        """Image."""
        return [TextContent(type="text", text="preview"), ImageContent(
            type="image", data=base64.b64encode(b"test-png").decode("ascii"), mimeType="image/png"
        )]

    def failure() -> str:
        """Failure."""
        raise ValueError("fixture failure")

    for name in ("solidworks_health_check", "solidworks_mass_properties", "solidworks_interference_check"):
        server._gate.remove_tool(name)
    server.mcp.add_tool(structured, name="solidworks_health_check")
    server.mcp.add_tool(image, name="solidworks_mass_properties", structured_output=False)
    server.mcp.add_tool(failure, name="solidworks_interference_check")
    server.mcp.run(transport="stdio")


async def _results(mode: str):
    env = {**os.environ, "SW_PROJECT_ROOT": str(ROOT), "SW_MCP_DISCOVERY": mode, "SW_MCP_APPROVAL": "auto"}
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).resolve()), "--fixture"],
                                   cwd=str(ROOT), env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            results = []
            for name in ("solidworks_health_check", "solidworks_mass_properties", "solidworks_interference_check"):
                if mode == "full":
                    results.append(await session.call_tool(name, {}))
                else:
                    results.append(await session.call_tool("sw_call_tool", {"name": name, "arguments": {}}))
            return results


def _assert_results(native, gateway):
    assert native[0].structuredContent == gateway[0].structuredContent == {"value": 42}
    assert [item.model_dump() for item in native[0].content] == [item.model_dump() for item in gateway[0].content]
    assert [item.model_dump() for item in native[1].content] == [item.model_dump() for item in gateway[1].content]
    assert native[1].content[1].type == "image"
    assert native[2].isError and gateway[2].isError
    assert "fixture failure" in native[2].content[0].text
    assert "fixture failure" in gateway[2].content[0].text


def test_stdio_gateway_preserves_structured_images_and_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_MCP_APPROVAL_DIR", str(tmp_path / "approvals"))
    _assert_results(asyncio.run(_results("full")), asyncio.run(_results("search")))


if __name__ == "__main__" and "--fixture" in sys.argv:
    _run_fixture_server()
