"""Authenticated, loopback-only MCP server."""
import os
import re
import secrets
from typing import Literal
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse
import json
import socket

def rpc(method, **params):
    path = os.environ.get("HOST_HELPER_SOCKET", "/host/maintenance/maintenance.sock")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(100)
            conn.connect(path)
            conn.sendall(json.dumps({"method": method, "params": params}).encode() + b"\n")
            with conn.makefile("rb") as f:
                raw = f.readline(4 * 1024 * 1024 + 1)
        if not raw or len(raw) > 4 * 1024 * 1024:
            raise RuntimeError("Invalid host helper response")
        response = json.loads(raw)
        if not response["ok"]:
            return {"error": response["error"]}
        return response["result"]
    except (OSError, ValueError, KeyError) as e:
        return {"error": "Host helper unavailable or response uncertain. Check service and poll status before retrying an operation.", "detail": str(e)}


mcp = FastMCP("CMD MCP - Linux filesystem diagnostics", host="127.0.0.1", port=3000,
              stateless_http=True, json_response=True,
              instructions="Disk, filesystem and scoped APT package maintenance. Reads need no extra approval. Never run repair unless the owner explicitly approved the exact partition and UUID after reviewing disk health, backups, and offline status. Runtime repair modifies data; do not retry an uncertain start. Poll status instead. Before an APT purge, show the full preview and obtain the owner's explicit approval of the exact package list and plan ID.")
read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
write = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

@mcp.tool(annotations=read)
def list_disks() -> dict:
    """Host block-device inventory, sizes, filesystem UUIDs and host mountpoints. No host files are changed."""
    return rpc("list_disks")

@mcp.tool(annotations=read)
def smart_health(device: str) -> dict:
    """Read SMART health and error logs for an whole host device, e.g. /dev/sdc. May wake a sleeping drive. Does not start tests or change settings."""
    return rpc("smart_health", device=device)

@mcp.tool(annotations=read)
def list_journal_boots() -> dict:
    """List current and recorded previous host boots from host system journal."""
    return rpc("list_journal_boots")

@mcp.tool(annotations=read)
def storage_journal(boot: Literal["current", "previous"] = "previous", lines: int = 100) -> dict:
    """Read up to 300 filtered host disk, filesystem, mount and fsck log messages from the selected boot."""
    return rpc("storage_journal", boot=boot, lines=lines)

@mcp.tool(annotations=read)
def filesystem_preview(device: str) -> dict:
    """Verify an unmounted ext2/3/4 partition, its UUID, and show check/repair commands without starting either. Refuses mounted or busy targets."""
    return rpc("filesystem_preview", device=device)

@mcp.tool(annotations=read)
def check_ext_filesystem(device: str, expected_uuid: str) -> dict:
    """Start a read-only forced e2fsck (-f -n) on a verified unmounted ext2/3/4 partition. UUID must match preview. Poll filesystem_job_status; does not change disk contents."""
    return rpc("check_ext_filesystem", device=device, expected_uuid=expected_uuid)

@mcp.tool(annotations=write)
def repair_ext_filesystem(device: str, expected_uuid: str, confirm: bool = False) -> dict:
    """DESTRUCTIVE: start e2fsck -f -p on a verified offline ext2/3/4 partition. Only safe automatic fixes; stops if more manual repair is required. Ask the owner for explicit approval of the exact UUID/device, confirm backups and verify disk health. Set confirm=true only after approval. Keep partition unmounted and host helper running. Poll status, never blindly retry."""
    return rpc("repair_ext_filesystem", device=device, expected_uuid=expected_uuid, confirm=confirm)

@mcp.tool(annotations=read)
def filesystem_job_status() -> dict:
    """Return latest check or repair job status, output and exit-code interpretation. No disk changes."""
    return rpc("filesystem_job_status")

@mcp.tool(annotations=read)
def package_cleanup_plan() -> dict:
    """Simulate host Ubuntu APT autoremove --purge. Lists old kernels and unused packages, running kernel and blocked reasons. No changes."""
    return rpc("package_cleanup_plan")

@mcp.tool(annotations=write)
def package_cleanup_apply(plan_id: str, confirm: bool = False) -> dict:
    """DESTRUCTIVE: purge only the packages in a freshly approved unchanged APT cleanup plan. Ask owner before setting confirm=true. Current/fallback kernel and critical packages are protected. Poll status, do not repeat an uncertain start."""
    return rpc("package_cleanup_apply", plan_id=plan_id, confirm=confirm)

@mcp.tool(annotations=read)
def package_cleanup_status() -> dict:
    """Return latest APT purge progress and exit result. No changes."""
    return rpc("package_cleanup_status")

def create_app():
    token = os.environ.get("MCP_AUTH_TOKEN", "")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", token):
        raise RuntimeError("MCP_AUTH_TOKEN must be a 64-character hexadecimal secret.")
    app = mcp.streamable_http_app()
    async def authenticated(scope, receive, send):
        if scope["type"] == "http":
            headers = [v for k, v in scope["headers"] if k.lower() == b"x-mcp-token"]
            if len(headers) != 1 or not secrets.compare_digest(headers[0], token.encode("ascii")):
                await JSONResponse({"error":"Unauthorized"}, status_code=401)(scope, receive, send)
                return
            if scope["path"] == "/health":
                await JSONResponse({"status":"ok"})(scope, receive, send)
                return
        await app(scope, receive, send)
    return authenticated

if __name__ == "__main__":
    uvicorn.run(create_app(), host="127.0.0.1", port=3000, access_log=False, proxy_headers=False)
