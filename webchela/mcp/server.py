import asyncio
import base64
import logging
import sys
import time

from mcp.server.fastmcp import FastMCP, Image

import webchela.core.protobuf.webchela_pb2 as webchela_pb2
from webchela.mcp.client import WebchelaClient
from webchela.mcp.config import Config


logger = logging.getLogger("webchela.mcp")


def build_task(request, *, urls, cookies, browser_type, geometry, proxy,
               instance_tab, scripts, return_screenshots):
    # Daemon-side browser.py prepends a "0" sentinel to every per-tab array
    # (cookies/scripts/screenshots) and then indexes it by tab position: index 0
    # is the blank tab, tab i uses element i. Because of that, cookies and
    # scripts lists must cover len(urls) + 1 positions and every element must be
    # either an empty string (skip) or a valid JSON value:
    #   - cookies[i]: a cookie object or a list of cookie objects (Selenium
    #     add_cookie), or "" when the tab needs no cookies;
    #   - scripts[i]: a JavaScript snippet or "" when the tab needs no script.
    # Empty lists fail inside fetch (IndexError -> 0 chunks), and JSON scalars
    # such as "0" crash json.loads → the whole task dies. Keep the daemon-side
    # sentinel for the blank tab and "" placeholders for the real tabs.
    if cookies and len(cookies) != len(urls):
        raise ValueError(
            "cookies length ({}) must match urls length ({})".format(len(cookies), len(urls)))

    if scripts and len(scripts) != len(urls):
        raise ValueError(
            "scripts length ({}) must match urls length ({})".format(len(scripts), len(urls)))

    cookies = [""] + [c or "" for c in cookies]
    scripts = [""] + [s or "" for s in scripts]

    task = webchela_pb2.Task(
        client_id=request.client_id,
        urls=urls,
        cookies=cookies,
        # Daemon screenshot modes are selector-based ("class:x", "css:x", "id:x",
        # "name:x", "tag:x", "xpath:x"); a bare selector without prefix crashes
        # fetch ("not enough values to unpack"). "css:body" captures the whole
        # <body> element, which is the closest built-in to a full-page screenshot.
        screenshots=["css:body"] * len(urls) if return_screenshots else [""] * len(urls),
        scripts=scripts,
        chunk_size=request.chunk_size,
        page_size=request.page_size,
        page_timeout=request.page_timeout,
        screenshot_timeout=request.screenshot_timeout,
        script_timeout=request.script_timeout,
        timeout=request.timeout,
        browser=webchela_pb2.Task.Browser(
            type=browser_type,
            geometry=geometry,
            instance=request.browser.instance,
            instance_tab=instance_tab,
            proxy=proxy,
        ),
    )

    return task


def truncate_body(body, max_chars):
    if len(body) <= max_chars:
        return body, False

    return body[:max_chars], True


def format_summary(result, body, truncated):
    lines = [
        "url: {}".format(result.page_url or result.url),
        "title: {}".format(result.page_title),
        "status_code: {}".format(result.status_code),
        "content_type: {}".format(result.content_type),
    ]

    if body is not None:
        lines.append("body_truncated: {}".format(truncated))
        lines.append("")
        lines.append(body)

    return "\n".join(lines)


def register_tools(mcp, config, client, request):
    @mcp.tool()
    async def get_daemon_load() -> dict:
        """Get webchela daemon load: cpu usage percent, free memory in bytes and scheduling score."""

        start = time.monotonic()
        load = await client.get_load()
        logger.info("tool get_daemon_load finished in %.2fs", time.monotonic() - start)

        return {"cpu_load": load.cpu_load, "mem_free": load.mem_free, "score": load.score}

    @mcp.tool()
    async def visit_pages(
        urls: list[str],
        cookies: list[str] = [],
        browser_type: str = "chrome",
        geometry: str = "",
        proxy: str = "",
        instance_tab: int = 1,
        scripts: list[str] = [],
        return_body: bool = True,
        return_screenshots: bool = False,
        max_body_chars: int = 0,
    ) -> list:
        """Visit one or more web pages in a real browser and collect results.

        Args:
            urls: page URLs to visit.
            cookies: cookies to set before opening each page, as JSON objects or arrays
                of cookie objects accepted by Selenium add_cookie, e.g.
                '{"name": "k", "value": "v", "domain": "example.com"}'. List length must
                match urls length (cookies[i] is applied to urls[i]); empty list means none.
            browser_type: "chrome" or "firefox".
            geometry: browser window geometry as WIDTHxHEIGHT (e.g. "1920x1080"), daemon default when empty.
            proxy: proxy server address for the browser session (e.g. "http://host:port"), empty for direct.
            instance_tab: how many tabs of the same job the daemon opens per browser instance.
            scripts: javascript snippets to execute on each page, script output is returned per URL.
                The list length must match the urls length (scripts[i] is applied to urls[i]).
            return_body: include page body text in the response.
            return_screenshots: include page screenshots as images.
            max_body_chars: max page body characters returned (0 = server default).
        """
        start = time.monotonic()
        logger.info("tool visit_pages started: {} url(s)".format(len(urls)))

        if not urls:
            raise ValueError("urls must not be empty")

        task = build_task(request,
                          urls=urls,
                          cookies=cookies,
                          browser_type=browser_type,
                          geometry=geometry,
                          proxy=proxy,
                          instance_tab=instance_tab,
                          scripts=scripts,
                          return_screenshots=return_screenshots)

        results = await client.run_task(task)

        limit = max_body_chars if max_body_chars > 0 else config.max_body_chars
        response = []
        screenshots = []

        for result in results:
            body = None
            truncated = False

            if return_body:
                body, truncated = truncate_body(result.page_body, limit)

            summary = format_summary(result, body, truncated)

            if return_screenshots and not result.screenshots:
                summary += "\nscreenshots: none captured"

            response.append(summary)

            if return_screenshots:
                for shot in result.screenshots:
                    screenshots.append(Image(data=base64.b64decode(shot)))

        response.extend(screenshots)

        logger.info("tool visit_pages finished in %.2fs: %s result(s)",
                    time.monotonic() - start, len(results))

        return response


class StaticTokenVerifier:
    """Single static bearer token, configured via WEBCHELA_MCP_HTTP_TOKEN."""

    def __init__(self, token):
        self._token = token

    async def verify_token(self, token):
        if token != self._token:
            return None

        from mcp.server.auth.provider import AccessToken

        return AccessToken(token=token, client_id="webchela-mcp-client", scopes=[])


def build_server(config, client, request):
    token_verifier = None
    auth_settings = None

    if config.transport == "http":
        from mcp.server.auth.settings import AuthSettings

        token_verifier = StaticTokenVerifier(config.http_token)
        auth_settings = AuthSettings(
            issuer_url="http://localhost",
            resource_server_url="http://localhost:{}".format(config.http_port),
            validate_token_resource=False,
        )

    mcp = FastMCP(
        "webchela",
        instructions="Browser automation via webchela daemon: visit pages, "
                     "read page bodies, take screenshots, run scripts.",
        token_verifier=token_verifier,
        auth=auth_settings)

    register_tools(mcp, config, client, request)

    return mcp


def run(config):
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    client = WebchelaClient(
        target=config.grpc_target,
        task_timeout=config.task_timeout,
        max_concurrent=config.max_concurrent,
        queue_timeout=config.queue_timeout)

    request = webchela_pb2.Task(
        client_id="mcp",
        chunk_size=16 * 1024 * 1024,
        page_size=10 * 1024 * 1024,
        page_timeout=90,
        screenshot_timeout=30,
        script_timeout=60,
        timeout=600,
        browser=webchela_pb2.Task.Browser(instance=1),
    )

    mcp = build_server(config, client, request)

    try:
        if config.transport == "http":
            logger.info("Starting webchela MCP server (http) on %s:%s",
                        config.http_host, config.http_port)
            mcp.settings.host = config.http_host
            mcp.settings.port = config.http_port
            mcp.run(transport="streamable-http")
        else:
            logger.info("Starting webchela MCP server (stdio)")
            mcp.run(transport="stdio")
    finally:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(client.close())
            else:
                loop.run_until_complete(client.close())
        except RuntimeError:
            pass
