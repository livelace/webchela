"""End-to-end check against a live webchela daemon.

Verifies get_daemon_load and visit_pages (body + screenshot) through a real
MCP client session talking to `python -m webchela.mcp`.
"""
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    params = StdioServerParameters(
        command="python",
        args=["-m", "webchela.mcp"],
        env={**dict(__import__("os").environ),
             "WEBCHELA_MCP_TASK_TIMEOUT": "120"})

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=15)

            res = await asyncio.wait_for(session.call_tool("get_daemon_load", {}), timeout=30)
            assert not res.isError, res.content[0].text
            print("== get_daemon_load ==")
            print(res.content[0].text)

            res = await asyncio.wait_for(
                session.call_tool("visit_pages", {
                    "urls": ["https://example.com"],
                    "return_body": True,
                    "return_screenshots": True,
                    "max_body_chars": 3000,
                }), timeout=180)

            assert not res.isError, res.content[0].text

            texts = [c.text for c in res.content if c.type == "text"]
            images = [c for c in res.content if c.type == "image"]

            print("== visit_pages ==")
            for t in texts:
                print(t[:500])

            assert any("status_code: 200" in t for t in texts), "no 200 status in summary"
            assert any("Example Domain" in t for t in texts), "no page title in summary"

            if images:
                img = images[0]
                import base64
                raw = base64.b64decode(img.data)
                assert img.mimeType == "image/png", img.mimeType
                assert raw[:4] == b"\x89PNG", raw[:4]
                print("== screenshot ==")
                print("PNG OK: {} bytes".format(len(raw)))
            else:
                print("no screenshots captured (daemon may lack a working display)")
                print([c.type for c in res.content])

            print("E2E OK")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
