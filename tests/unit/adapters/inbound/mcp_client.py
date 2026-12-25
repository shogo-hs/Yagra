"""Helpers that talk to the Yagra MCP server through a real in-memory MCP session."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest


def _request(send: Callable[[Any], Awaitable[Any]]) -> dict[str, Any]:
    """Connects a client to the server and returns the reply in wire format."""
    pytest.importorskip("mcp")
    from yagra.adapters.inbound.mcp_server import create_mcp_server

    async def _run() -> Any:
        try:
            from mcp.shared.memory import create_connected_server_and_client_session as connect
        except ImportError:  # mcp 2.x
            from mcp.client import Client as connect
        async with connect(create_mcp_server()) as session:
            return await send(session)

    reply: dict[str, Any] = asyncio.run(_run()).model_dump(by_alias=True, mode="json")
    return reply


def list_tools() -> dict[str, dict[str, Any]]:
    """Returns the tools the server advertises, keyed by name."""
    return {tool["name"]: tool for tool in _request(lambda s: s.list_tools())["tools"]}


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Calls a tool and returns the ``tools/call`` result."""
    return _request(lambda s: s.call_tool(name, arguments))
