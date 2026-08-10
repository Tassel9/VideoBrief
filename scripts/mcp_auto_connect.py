#!/usr/bin/env python3
"""Auto-connect all registered MCP servers on startup."""
import asyncio, os, sys, time
sys.path.insert(0, '/app')

async def main():
    # Wait for API to be ready
    for _ in range(30):
        try:
            import urllib.request
            urllib.request.urlopen('http://localhost:8000/health')
            break
        except Exception:
            await asyncio.sleep(2)
    else:
        print("API not ready after 60s, skipping MCP auto-connect")
        return

    # Auto-connect
    os.environ.setdefault('MCP_ENABLED', '1')
    from mcp.tool_manager import MCPToolManager
    from mcp.mcp_registry import MCPServerRegistry

    tm = MCPToolManager(api_key='_startup_', base_url='http://localhost', model='_startup_')
    tm._ensure_mcp_runtime()
    reg = MCPServerRegistry.from_env()
    tm.set_mcp_registry(reg)
    if reg is None:
        return

    for server in reg.list():
        try:
            await tm.connect_mcp_server(
                server.name,
                context={"user_id": "_startup_", "conv_id": "_global_"},
            )
            print(f"MCP auto-connected: {server.name}")
        except Exception as e:
            print(f"MCP auto-connect failed {server.name}: {e}")

if __name__ == '__main__':
    asyncio.run(main())
