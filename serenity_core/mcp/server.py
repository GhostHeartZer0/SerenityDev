"""MCP (Model Context Protocol) StreamableHTTP, SSE, and JSON-RPC router."""

import asyncio
import hmac
import json
import os
import subprocess
import uuid
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from serenity_core import state
from serenity_core.security.vault import LOCAL_API_KEY, get_expected_mcp_token, raw_env_key
from serenity_core.tools.executor import (
    _update_mcp_roots_from_params,
    dispatch_tool_call,
    get_primary_workspace_dir,
)

log_message = state.log_message
router = APIRouter()

MCP_SERVER_INFO = {
    "name": "SerenityDev Secure MCP Server",
    "version": "1.5.0"
}

MCP_TOOLS_DEFINITIONS = [
    {
        "name": "read_file",
        "description": "Read contents of a workspace file with optional line range slicing.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to file"},
                "start_line": {"type": "integer", "description": "1-indexed start line"},
                "end_line": {"type": "integer", "description": "1-indexed end line"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "write_file",
        "description": "Write or overwrite content in a workspace file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to target file"},
                "content": {"type": "string", "description": "Content to write"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["path", "content"]
        }
    },
    {
        "name": "list_directory",
        "description": "List files and subdirectories in a directory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory path"},
                "depth": {"type": "integer", "description": "Optional traversal depth (1-3)"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["path"]
        }
    },
    {
        "name": "get_workspace_overview",
        "description": "Get a compact filtered directory tree of the active workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_depth": {"type": "integer", "description": "Maximum tree depth (default 2)"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            }
        }
    },
    {
        "name": "grep_search",
        "description": "Search workspace files using regular expression or literal string.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Regex or string search query"},
                "path": {"type": "string", "description": "Directory or file path to search"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "insert_edit_into_file",
        "description": "Insert new content after target content in a workspace file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Target file path"},
                "target_content": {"type": "string", "description": "Target text after which insertion occurs"},
                "new_content": {"type": "string", "description": "Content to insert"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["path", "target_content", "new_content"]
        }
    },
    {
        "name": "replace_string_in_file",
        "description": "Replace existing string with new content in a workspace file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Target file path"},
                "target_content": {"type": "string", "description": "Existing text to replace"},
                "new_content": {"type": "string", "description": "Replacement content"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["path", "target_content", "new_content"]
        }
    },
    {
        "name": "run_command",
        "description": "Execute terminal command securely in workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Command string to run"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["command"]
        }
    },
    {
        "name": "store_memory",
        "description": "Store persistent knowledge or decisions in the long-term memory database.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Unique key identifier for the memory"},
                "category": {"type": "string", "description": "Category (architecture, decisions, code_patterns, preferences, general)"},
                "content": {"type": "string", "description": "Detailed persistent content to remember"}
            },
            "required": ["key", "category", "content"]
        }
    },
    {
        "name": "query_memory",
        "description": "Search the persistent long-term memory database for past architectural decisions, patterns, or facts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query or keyword"},
                "category": {"type": "string", "description": "Optional category filter"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "update_memory",
        "description": "Update an existing long-term memory entry.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Key of the memory to update"},
                "content": {"type": "string", "description": "New content"}
            },
            "required": ["key", "content"]
        }
    },
    {
        "name": "delete_memory",
        "description": "Delete a long-term memory entry by key.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Key of the memory to delete"}
            },
            "required": ["key"]
        }
    },
    {
        "name": "semantic_search",
        "description": "Semantically search workspace code, symbols, and functions using the local SemanticVault index.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language or symbol query"},
                "top_k": {"type": "integer", "description": "Maximum number of ranked hits (default 8)"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            },
            "required": ["query"]
        }
    },
    {
        "name": "get_diagnostics",
        "description": "Query live IDE LSP errors and warnings for the workspace or a specific file.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Optional relative or absolute file path"},
                "severity": {"type": "string", "description": "Optional severity filter (error, warning)"},
                "workspace_dir": {"type": "string", "description": "Optional workspace root override"}
            }
        }
    }
]

MCP_RESOURCES_DEFINITIONS = [
    {
        "uri": "workspace://files",
        "name": "Workspace Files",
        "description": "Directory and file structure of the active workspace",
        "mimeType": "application/json"
    },
    {
        "uri": "workspace://git_status",
        "name": "Git Status",
        "description": "Real-time working tree status and diff summary of the active workspace",
        "mimeType": "text/plain"
    },
    {
        "uri": "workspace://semantic_vault",
        "name": "Semantic Vault Index",
        "description": "Indexed workspace code chunks and distilled SemanticVault insights",
        "mimeType": "application/json"
    },
    {
        "uri": "workspace://diagnostics",
        "name": "Workspace Diagnostics",
        "description": "Live LSP errors and warnings synced from SerenityIDE",
        "mimeType": "application/json"
    }
]

MCP_PROMPTS_DEFINITIONS = []


def verify_mcp_auth(request: Request, optional: bool = False):
    """Verifies X-PQC-Sig-V2 (or Bearer token when PQC auth is not strictly enforced)."""
    enforce_pqc = os.environ.get("ENFORCE_PQC_AUTH", "false").lower() in ("true", "1", "yes")
    enforce_mcp = os.environ.get("ENFORCE_MCP_AUTH", "false").lower() in ("true", "1", "yes")

    if getattr(request.state, "pqc_verified", False):
        return

    client_host = getattr(request.client, "host", "") if request.client else ""
    if client_host in ("127.0.0.1", "::1", "localhost") and not (enforce_pqc or enforce_mcp):
        return

    if enforce_pqc:
        if optional and not request.headers.get("X-PQC-Sig-V2"):
            return
        raise HTTPException(status_code=401, detail="Unauthorized: Valid X-PQC-Sig-V2 signature required for MCP.")

    if enforce_mcp:
        expected_token = get_expected_mcp_token()
        
        auth_header = request.headers.get("authorization", "").strip()
        bearer_header = request.headers.get("bearer", "").strip()
        api_key_header = request.headers.get("x-api-key", "").strip()
        token_param = request.query_params.get("token", "").strip()
        
        provided_token = ""
        if auth_header.lower().startswith("bearer "):
            provided_token = auth_header[7:].strip()
        elif auth_header:
            provided_token = auth_header
        elif bearer_header:
            provided_token = bearer_header
        elif api_key_header:
            provided_token = api_key_header
        elif token_param:
            provided_token = token_param
            
        if not provided_token and optional:
            return

        valid_tokens = [expected_token]
        if LOCAL_API_KEY:
            valid_tokens.append(LOCAL_API_KEY)
        if raw_env_key:
            valid_tokens.append(raw_env_key)

        matched = any(hmac.compare_digest(provided_token, v) for v in valid_tokens if v)
        if not provided_token or not matched:
            raise HTTPException(status_code=401, detail="Unauthorized: Invalid or missing MCP Bearer Token")

def execute_mcp_tool_call(tool_name: str, args: dict) -> tuple[str, bool]:
    """Executes MCP tool call securely via central dispatch engine, returning (result_text, is_error)."""
    ws = args.get("workspace_dir") or args.get("workspace") if isinstance(args, dict) else None
    res = state.get_attr("dispatch_tool_call", dispatch_tool_call)(tool_name, args, mode="agent", step_num=1, workspace_dir=ws)
    return res["raw_output"] or res["tool_context"].strip(), res["is_error"]

def read_mcp_resource(uri: str, req_workspace: Optional[str] = None) -> tuple[dict, bool]:
    """Reads dynamic MCP resource content for supported URIs. Returns (content_dict, is_error)."""
    ws = get_primary_workspace_dir(req_workspace)
    if uri == "workspace://files":
        try:
            entries = []
            ignore_dirs = {".git", ".venv", "venv", "node_modules", "__pycache__", ".idea", ".vscode-test", "dist", "out", ".serenity_cache", ".pytest_cache"}
            for root, dirs, files in os.walk(ws):
                dirs[:] = [d for d in dirs if d not in ignore_dirs and not d.startswith(".")]
                rel_root = os.path.relpath(root, ws)
                for f in files:
                    if f.startswith(".env") or f == ".DS_Store" or f == "Thumbs.db":
                        continue
                    rel_path = f if rel_root == "." else os.path.join(rel_root, f).replace("\\", "/")
                    entries.append(rel_path)
                    if len(entries) >= 500:
                        break
                if len(entries) >= 500:
                    break
            return {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps({"workspace": ws, "files": sorted(entries), "total_listed": len(entries)}, indent=2)
            }, False
        except Exception as e:
            return {"error": f"Failed to list workspace files: {e}"}, True

    elif uri == "workspace://git_status":
        try:
            res = subprocess.run(
                ["git", "status", "-s"],
                cwd=ws,
                capture_output=True,
                text=True,
                timeout=5
            )
            out = res.stdout.strip() if res.returncode == 0 else (res.stderr.strip() or "git status failed")
            return {
                "uri": uri,
                "mimeType": "text/plain",
                "text": out if out else "(working tree clean)"
            }, False
        except Exception as e:
            return {"error": f"Failed to inspect git status: {e}"}, True

    elif uri == "workspace://semantic_vault":
        try:
            from serenity_core.tools.semantic_vault import SemanticVault, TurboVecIndex

            vault = SemanticVault()
            idx = TurboVecIndex(vault)
            idx.index_workspace(ws)
            stats = idx.get_stats(ws)
            insights = vault.get_recent_grounding(limit=6)
            return {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(
                    {"workspace": ws, "stats": stats, "recent_insights": insights},
                    indent=2,
                ),
            }, False
        except Exception as e:
            return {"error": f"Failed to read semantic_vault: {e}"}, True

    elif uri == "workspace://diagnostics":
        try:
            from serenity_core.tools.diagnostics import global_diagnostics_store

            diags = global_diagnostics_store.get_diagnostics(ws, limit=100)
            return {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps({"workspace": ws, "count": len(diags), "diagnostics": diags}, indent=2),
            }, False
        except Exception as e:
            return {"error": f"Failed to read workspace diagnostics: {e}"}, True

    return {"error": f"Unknown resource URI '{uri}'"}, True

def process_mcp_rpc_message(body: dict) -> tuple[Optional[dict], int]:
    """Processes MCP JSON-RPC 2.0 messages across HTTP, SSE, and STDIO transports."""
    req_id = body.get("id")
    method = body.get("method")
    params = body.get("params", {})
    if not isinstance(params, dict):
        params = {}

    log_message(f"[MCP RPC] Received method '{method}' (id: {req_id})")

    # 1. Initialization
    if method == "initialize":
        _update_mcp_roots_from_params(params)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                "capabilities": {
                    "tools": {"listChanged": True},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False}
                },
                "serverInfo": MCP_SERVER_INFO
            }
        }, 200

    # 1b. Stateless Server Discovery (MCP 2026-07-28 specification)
    elif method in ["server/discover", "discover"]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "supportedVersions": ["2024-11-05", "2026-07-28"],
                "capabilities": {
                    "tools": {"listChanged": True},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False}
                },
                "serverInfo": MCP_SERVER_INFO,
                "instructions": "SerenityDev MCP server providing autonomous workspace tools, memory lifecycle, and git inspection."
            }
        }, 200

    # 2. Handshake notifications & ping
    elif method in ["notifications/initialized", "initialized", "notifications/roots/list_changed", "roots/list_changed"] or (method and method.startswith("notifications/")) or req_id is None:
        if method in ["notifications/roots/list_changed", "roots/list_changed"]:
            _update_mcp_roots_from_params(params)
            log_message("[MCP RPC] Client workspace roots updated")
        if req_id is not None:
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}, 200
        return None, 202

    elif method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}, 200

    # 2b. Subscriptions cancel
    elif method in ["subscriptions/cancel", "subscriptions/unsubscribe", "subscriptions/close"]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "status": "closed",
                "_meta": {
                    "io.modelcontextprotocol/subscriptionId": req_id
                }
            }
        }, 200

    # 3. Tool Discovery
    elif method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": MCP_TOOLS_DEFINITIONS
            }
        }, 200

    # 4. Tool Execution
    elif method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or params.get("parameters") or {}
        if isinstance(tool_args, str):
            try:
                tool_args = json.loads(tool_args)
            except Exception:
                tool_args = {"raw_input": tool_args}

        result_text, is_error = execute_mcp_tool_call(tool_name, tool_args)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": str(result_text)
                    }
                ],
                "isError": is_error
            }
        }, 200

    # 5. Dynamic Resources
    elif method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": MCP_RESOURCES_DEFINITIONS
            }
        }, 200

    elif method == "resources/read":
        uri = params.get("uri", "")
        res_data, is_error = read_mcp_resource(uri, req_workspace=params.get("workspace_dir"))
        if is_error:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32602,
                    "message": res_data.get("error", "Resource read error")
                }
            }, 200
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [res_data]
            }
        }, 200

    # 6. Prompts Discovery & Inspection
    elif method == "prompts/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "prompts": MCP_PROMPTS_DEFINITIONS
            }
        }, 200

    elif method == "prompts/get":
        prompt_name = params.get("name", "")
        found = next((p for p in MCP_PROMPTS_DEFINITIONS if p.get("name") == prompt_name), None)
        if not found:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32602,
                    "message": f"Prompt '{prompt_name}' not found"
                }
            }, 200
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "description": found.get("description", ""),
                "messages": found.get("messages", [])
            }
        }, 200

    # 7. Fallback Method Handler
    else:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32601,
                "message": f"Method '{method}' not found"
            }
        }, 200

SSE_HEADERS = {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "Transfer-Encoding": "chunked",
    "X-Accel-Buffering": "no"
}

@router.api_route("/mcp", methods=["GET", "POST"])
async def mcp_streamable_http_endpoint(request: Request):
    """StreamableHTTP Model Context Protocol (MCP) endpoint for Google AI Edge Gallery & external clients."""
    # HTTPS Enforcement
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
    host = request.headers.get("host", "").lower().split(":")[0]
    client_host = getattr(request.client, "host", "") if request.client else ""
    enforce_https = os.environ.get("ENFORCE_MCP_HTTPS", "true").lower() in ("true", "1", "yes")

    if enforce_https and scheme != "https" and host not in ("localhost", "127.0.0.1", "::1") and client_host not in ("localhost", "127.0.0.1", "::1"):
        raise HTTPException(status_code=403, detail="HTTPS required for MCP endpoints. Request must use https:// or proxy header X-Forwarded-Proto: https")

    # Optional Bearer / API Key header check
    verify_mcp_auth(request, optional=(request.method == "GET"))

    if request.method == "GET":
        if "text/event-stream" in request.headers.get("accept", "").lower():
            is_test_client = bool(request.client and request.client.host == "testclient")
            async def mcp_get_sse():
                yield ": connected\n\n"
                if is_test_client:
                    return
                while not await request.is_disconnected():
                    await asyncio.sleep(15)
                    yield ": keepalive\n\n"
            return StreamingResponse(mcp_get_sse(), media_type="text/event-stream", headers=SSE_HEADERS)
        return JSONResponse({
            "status": "online",
            "protocol": "Model Context Protocol (MCP)",
            "transport": "StreamableHTTP",
            "server": MCP_SERVER_INFO
        })

    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}, "id": None})

    req_id = body.get("id")
    method = body.get("method")
    params = body.get("params", {})

    log_message(f"[MCP Endpoint] Received method '{method}' (id: {req_id})")

    # Subscriptions Listen (MCP 2026-07-28 stateless notification stream)
    if method in ["subscriptions/listen", "listen"]:
        requested_notifications = params.get("notifications", {})
        accept_header = request.headers.get("accept", "").lower()

        ack_event = {
            "jsonrpc": "2.0",
            "method": "notifications/subscriptions/acknowledged",
            "params": {
                "notifications": requested_notifications,
                "_meta": {
                    "io.modelcontextprotocol/subscriptionId": req_id
                }
            }
        }

        if "text/event-stream" in accept_header or "*/*" in accept_header or not accept_header:
            is_test_client = bool(request.client and request.client.host == "testclient")

            async def subscription_stream():
                yield f"data: {json.dumps(ack_event)}\n\n"
                if is_test_client:
                    return
                try:
                    while True:
                        await asyncio.sleep(15)
                        if await request.is_disconnected():
                            break
                        yield ": keepalive\n\n"
                except (asyncio.CancelledError, GeneratorExit):
                    pass
                except Exception:
                    pass

            return StreamingResponse(
                subscription_stream(),
                media_type="text/event-stream",
                headers=SSE_HEADERS
            )
        else:
            return JSONResponse({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "notifications": requested_notifications,
                    "_meta": {
                        "io.modelcontextprotocol/subscriptionId": req_id
                    }
                }
            })

    resp_content, status_code = process_mcp_rpc_message(body)
    if resp_content is None:
        return Response(status_code=status_code)
    return JSONResponse(status_code=status_code, content=resp_content)

@router.api_route("/.well-known/oauth-protected-resource", methods=["GET", "HEAD", "OPTIONS"])
@router.api_route("/.well-known/oauth-protected-resource/{resource_path:path}", methods=["GET", "HEAD", "OPTIONS"])
async def oauth_protected_resource_endpoint(request: Request, resource_path: Optional[str] = None):
    """RFC 9728 OAuth 2.0 Protected Resource Metadata for MCP clients."""
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
    host = request.headers.get("host", request.url.netloc)
    mcp_url = f"{scheme}://{host}/mcp"
    return JSONResponse({
        "resource": mcp_url,
        "authorization_servers": [],
        "bearer_methods_supported": ["header", "query"],
        "scopes_supported": ["mcp"]
    })

mcp_sse_sessions: dict[str, asyncio.Queue] = {}

@router.get("/mcp/sse")
async def mcp_sse_endpoint(request: Request):
    """Local SSE MCP transport connection endpoint."""
    verify_mcp_auth(request, optional=True)
    session_id = uuid.uuid4().hex
    queue: asyncio.Queue = asyncio.Queue()
    mcp_sse_sessions[session_id] = queue

    async def sse_event_stream():
        try:
            yield f"event: endpoint\ndata: /mcp/messages?sessionId={session_id}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: message\ndata: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            mcp_sse_sessions.pop(session_id, None)

    return StreamingResponse(sse_event_stream(), media_type="text/event-stream", headers=SSE_HEADERS)

@router.post("/mcp/messages")
async def mcp_messages_endpoint(request: Request):
    """Local SSE MCP message receiver endpoint."""
    verify_mcp_auth(request, optional=False)
    session_id = request.query_params.get("sessionId")
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}, "id": None})

    resp_content, status_code = process_mcp_rpc_message(body)
    if session_id and session_id in mcp_sse_sessions:
        if resp_content is not None:
            await mcp_sse_sessions[session_id].put(resp_content)
        return Response(status_code=202)
    else:
        if resp_content is None:
            return Response(status_code=status_code)
        return JSONResponse(status_code=status_code, content=resp_content)

