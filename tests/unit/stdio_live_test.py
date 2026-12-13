"""Live stdio transport check: real MCP client against `python -m webchela.mcp`."""
import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    params = StdioServerParameters(command="python", args=["-m", "webchela.mcp"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await asyncio.wait_for(session.initialize(), timeout=15)
            print("stdio initialize OK:", init.serverInfo.name)

            tools = await asyncio.wait_for(session.list_tools(), timeout=15)
            print("tools:", sorted(t.name for t in tools.tools))

            # visit_pages without a daemon -> MCP tool error with diagnostics.
            res = await asyncio.wait_for(
                session.call_tool("visit_pages", {"urls": ["https://example.com"]}),
                timeout=20)
            assert res.isError, "expected tool error without daemon"
            assert "UNAVAILABLE" in res.content[0].text
            print("visit_pages without daemon -> isError with diagnostics: OK")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
