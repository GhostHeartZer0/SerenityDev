"""MCP package exports."""

from serenity_core.mcp.server import (
    MCP_PROMPTS_DEFINITIONS,
    MCP_RESOURCES_DEFINITIONS,
    MCP_SERVER_INFO,
    MCP_TOOLS_DEFINITIONS,
    SSE_HEADERS,
    execute_mcp_tool_call,
    mcp_sse_sessions,
    process_mcp_rpc_message,
    read_mcp_resource,
    router,
    verify_mcp_auth,
)

__all__ = [
    "MCP_PROMPTS_DEFINITIONS",
    "MCP_RESOURCES_DEFINITIONS",
    "MCP_SERVER_INFO",
    "MCP_TOOLS_DEFINITIONS",
    "SSE_HEADERS",
    "execute_mcp_tool_call",
    "mcp_sse_sessions",
    "process_mcp_rpc_message",
    "read_mcp_resource",
    "router",
    "verify_mcp_auth",
]
