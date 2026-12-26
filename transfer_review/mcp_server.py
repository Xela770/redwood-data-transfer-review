"""The locked tool set as an MCP server. The investigator itself works through this server.

    python -m transfer_review.mcp_server --request <request id>

One server serves one request. The request is fixed at start-up and no caller can change it."""
from __future__ import annotations

import argparse
import asyncio

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import requests, store
from .tools import ToolBox


def build(box: ToolBox) -> Server:
    async def list_tools(ctx, params):
        return types.ListToolsResult(tools=[
            types.Tool(name=s["name"], description=s["description"], input_schema=s["input_schema"]) for s in box.specs()])

    async def call_tool(ctx, params):
        text, refused = box.call(params.name, params.arguments or {})
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=refused)

    return Server("transfer-review", version="1.0.0", on_list_tools=list_tools, on_call_tool=call_tool)


async def _serve(request_id: str) -> None:
    run_id = store.start(request_id, "outside MCP client")
    server = build(ToolBox(requests.get(request_id), lambda kind, data: store.event(run_id, kind, data)))
    async with stdio_server() as (r, w):
        await server.run(r, w, server.create_initialization_options())


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--request", required=True)
    asyncio.run(_serve(p.parse_args().request))
