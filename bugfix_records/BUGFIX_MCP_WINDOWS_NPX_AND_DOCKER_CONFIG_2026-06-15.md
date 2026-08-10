# BUGFIX: MCP Windows npx launch and Docker config sync

Date: 2026-06-15

## Symptom

- Frontend MCP connector test showed `MCP server test failed: [WinError 2]`.
- The running Docker backend on port `8010` still used stale `bilibili-mcp-js` config, so local source edits did not affect the browser session.

## Root Cause

- `asyncio.create_subprocess_exec("npx", ...)` does not resolve `npx.cmd` via `PATHEXT` on Windows, so stdio MCP launch failed before the server process started.
- `config/` was copied into the Docker image but not mounted, so MCP registry edits through the UI or local files could diverge from the running container.
- The previous default Bilibili package was less stable for the tested search flow than `@wangshunnn/bilibili-mcp-server`.

## Fix

- Added shell-free stdio command resolution in `mcp/mcp_client.py`, including Windows `PATHEXT` handling and clearer stderr-tail diagnostics.
- Switched `bilibili-search` registry config to `npx -y @wangshunnn/bilibili-mcp-server` and marked its read-only tools as low risk/no approval.
- Mounted `./config` into `/app/config` in Docker Compose so the running backend reads the same MCP registry as the workspace.
- Corrected `/mcp/servers` to report active connected MCP tools.

## Verification

- `python -m pytest tests/test_mcp_client.py tests/test_mcp_tool_manager.py` -> 10 passed.
- `GET http://127.0.0.1:8010/health` -> 200.
- `POST http://127.0.0.1:8010/mcp/servers/test` for `npx -y @wangshunnn/bilibili-mcp-server` -> success, 3 tools.
- Chat request using `bilibili-search` triggered real `search_videos` MCP calls and returned Bilibili results.
