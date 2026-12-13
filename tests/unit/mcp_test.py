import asyncio
import base64
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import grpc
from grpc import aio

import webchela.core.protobuf.webchela_pb2 as webchela_pb2
import webchela.core.protobuf.webchela_pb2_grpc as webchela_pb2_grpc

from webchela.mcp.client import (
    QueueTimeoutError,
    StreamInterruptedError,
    WebchelaClient,
    WebchelaClientError,
)
from webchela.mcp.config import Config, ConfigError
from webchela.mcp.server import build_task, format_summary, truncate_body


def _fake_server(config, client, request):
    from mcp.server.fastmcp import FastMCP
    from webchela.mcp.server import register_tools

    mcp = FastMCP("webchela-test")
    register_tools(mcp, config, client, request)
    return mcp


class FakeDaemon(webchela_pb2_grpc.ServerServicer):
    """Reproduces the daemon RunTask chunking protocol (browser.py)."""

    def __init__(self, results=None, drop_last_end=False, chunk_size=64):
        self.results = results if results is not None else []
        self.drop_last_end = drop_last_end
        self.chunk_size = chunk_size
        self.tasks = []

    async def GetLoad(self, request, context):
        return webchela_pb2.Load(cpu_load=42, mem_free=1024 * 1024 * 100, score=7)

    async def RunTask(self, task, context):
        self.tasks.append(webchela_pb2.Task())
        self.tasks[-1].CopyFrom(task)

        for result in self.results:
            payload = result.SerializeToString()

            if len(payload) > self.chunk_size:
                parts = [payload[i:i + self.chunk_size]
                         for i in range(0, len(payload), self.chunk_size)]
            else:
                parts = [payload]

            for i, part in enumerate(parts):
                if i == len(parts) - 1 and not (self.drop_last_end and result is self.results[-1]):
                    yield webchela_pb2.Chunk(chunk=part, end=True)
                else:
                    yield webchela_pb2.Chunk(chunk=part, end=False)


async def _start_server(servicer):
    server = aio.server()
    webchela_pb2_grpc.add_ServerServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    return server, "127.0.0.1:{}".format(port)


def _make_result(uuid="u1", body="hello world", screenshots=None):
    result = webchela_pb2.Result(
        UUID=uuid,
        page_url="https://example.com",
        page_title="Example",
        page_body=body,
        status_code=200,
        content_type="text/html",
        url="https://example.com",
    )

    for shot in (screenshots or []):
        result.screenshots.append(shot)

    return result


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class ConfigTest(unittest.TestCase):
    def test_defaults(self):
        config = Config(env={})
        self.assertEqual(config.grpc_target, "localhost:50051")
        self.assertEqual(config.transport, "stdio")
        self.assertEqual(config.max_concurrent, 2)
        self.assertEqual(config.max_body_chars, 20000)

    def test_env_overrides_defaults(self):
        config = Config(env={
            "WEBCHELA_GRPC_TARGET": "daemon:9999",
            "WEBCHELA_MCP_TRANSPORT": "http",
            "WEBCHELA_MCP_HTTP_TOKEN": "secret",
            "WEBCHELA_MCP_HTTP_PORT": "9090",
            "WEBCHELA_MCP_MAX_CONCURRENT": "5",
            "WEBCHELA_MCP_TASK_TIMEOUT": "12.5",
            "WEBCHELA_MCP_MAX_BODY_CHARS": "1000",
        })
        self.assertEqual(config.grpc_target, "daemon:9999")
        self.assertEqual(config.transport, "http")
        self.assertEqual(config.http_token, "secret")
        self.assertEqual(config.http_port, 9090)
        self.assertEqual(config.max_concurrent, 5)
        self.assertEqual(config.task_timeout, 12.5)
        self.assertEqual(config.max_body_chars, 1000)

    def test_args_override_env(self):
        env = {"WEBCHELA_GRPC_TARGET": "from-env:1"}
        args = type("Args", (), {"grpc_target": "from-args:2"})()
        config = Config(env=env, args=args)
        self.assertEqual(config.grpc_target, "from-args:2")

    def test_http_without_token_fails_fast(self):
        with self.assertRaises(ConfigError):
            Config(env={"WEBCHELA_MCP_TRANSPORT": "http"})

    def test_invalid_transport(self):
        with self.assertRaises(ConfigError):
            Config(env={"WEBCHELA_MCP_TRANSPORT": "grpc"})


class ChunkReassemblyTest(unittest.TestCase):
    def test_single_chunk_results(self):
        servicer = FakeDaemon(results=[_make_result("u1"), _make_result("u2", body="b2")])
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))
        client = WebchelaClient(target)

        task = webchela_pb2.Task(urls=["https://example.com"])
        results = loop.run_until_complete(client.run_task(task))

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].UUID, "u1")
        self.assertEqual(results[1].page_body, "b2")

        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_multi_chunk_result_is_reassembled(self):
        big_body = "x" * 1000
        servicer = FakeDaemon(results=[_make_result("u1", body=big_body)], chunk_size=64)
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))
        client = WebchelaClient(target)

        task = webchela_pb2.Task(urls=["https://example.com"])
        results = loop.run_until_complete(client.run_task(task))

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].page_body, big_body)

        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_interrupted_stream_raises(self):
        servicer = FakeDaemon(results=[_make_result("u1")], drop_last_end=True)
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))
        client = WebchelaClient(target)

        task = webchela_pb2.Task(urls=["https://example.com"])

        with self.assertRaises(StreamInterruptedError):
            loop.run_until_complete(client.run_task(task))

        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_get_load(self):
        servicer = FakeDaemon()
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))
        client = WebchelaClient(target)

        load = loop.run_until_complete(client.get_load())
        self.assertEqual(load.cpu_load, 42)
        self.assertEqual(load.score, 7)

        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()


class ConcurrencyTest(unittest.TestCase):
    def test_extra_task_waits_for_slot(self):
        servicer = FakeDaemon(results=[_make_result("u1")])
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))

        # max_concurrent=1: second task must wait for the first to finish.
        client = WebchelaClient(target, max_concurrent=1, queue_timeout=5.0)

        async def scenario():
            slow = webchela_pb2.Task(urls=["https://slow.test"])

            first = asyncio.create_task(client.run_task(slow))
            await asyncio.sleep(0.05)
            second = asyncio.create_task(client.run_task(slow))

            done, pending = await asyncio.wait({first}, timeout=2.0)
            self.assertIn(first, done, "first task should complete while second waits")
            self.assertFalse(second.done(), "second task should be waiting for the slot")

            second_result = await second
            self.assertEqual(len(second_result), 1)

        loop.run_until_complete(scenario())
        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_queue_timeout_rejects_task(self):
        servicer = FakeDaemon(results=[_make_result("u1")])
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))

        client = WebchelaClient(target, max_concurrent=1, queue_timeout=0.2)

        async def scenario():
            slow = webchela_pb2.Task(urls=["https://slow.test"])

            async def hold_slot():
                async with client._semaphore:
                    await asyncio.sleep(1.0)

            holder = asyncio.create_task(hold_slot())
            await asyncio.sleep(0.05)

            with self.assertRaises(QueueTimeoutError):
                await client.run_task(slow)

            await holder

        loop.run_until_complete(scenario())
        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()


class ToolsTest(unittest.TestCase):
    def _request(self):
        return webchela_pb2.Task(
            client_id="mcp",
            chunk_size=16 * 1024 * 1024,
            page_size=10 * 1024 * 1024,
            page_timeout=30,
            screenshot_timeout=15,
            script_timeout=30,
            timeout=60,
            browser=webchela_pb2.Task.Browser(instance=1),
        )

    def test_build_task_maps_parameters(self):
        request = self._request()
        task = build_task(request,
                          urls=["https://a.test", "https://b.test"],
                          cookies=['{"name": "sid", "value": "abc", "domain": "a.test"}',
                                   '{"name": "sid", "value": "def", "domain": "b.test"}'],
                          browser_type="firefox",
                          geometry="1280x720",
                          proxy="http://proxy:3128",
                          instance_tab=3,
                          scripts=["return document.title;", "return 1;"],
                          return_screenshots=True)

        self.assertEqual(list(task.urls), ["https://a.test", "https://b.test"])
        # daemon-side fetch prepends a blank-tab placeholder, hence the leading ""
        self.assertEqual(list(task.cookies),
                         ["", '{"name": "sid", "value": "abc", "domain": "a.test"}',
                          '{"name": "sid", "value": "def", "domain": "b.test"}'])
        self.assertEqual(task.browser.type, "firefox")
        self.assertEqual(task.browser.geometry, "1280x720")
        self.assertEqual(task.browser.proxy, "http://proxy:3128")
        self.assertEqual(task.browser.instance_tab, 3)
        self.assertEqual(list(task.scripts),
                         ["", "return document.title;", "return 1;"])
        self.assertEqual(list(task.screenshots), ["css:body", "css:body"])

    def test_build_task_rejects_mismatched_per_url_lists(self):
        request = self._request()

        with self.assertRaises(ValueError):
            build_task(request, urls=["https://a.test"],
                       cookies=["a=1", "b=2"], browser_type="chrome",
                       geometry="", proxy="", instance_tab=1,
                       scripts=[], return_screenshots=False)

        with self.assertRaises(ValueError):
            build_task(request, urls=["https://a.test"],
                       cookies=[], browser_type="chrome",
                       geometry="", proxy="", instance_tab=1,
                       scripts=["return 1;", "return 2;"], return_screenshots=False)

    def test_build_task_without_screenshots(self):
        request = self._request()
        task = build_task(request,
                          urls=["https://a.test"],
                          cookies=[], browser_type="chrome", geometry="",
                          proxy="", instance_tab=1, scripts=[],
                          return_screenshots=False)
        # blank-tab placeholder keeps daemon-side per-tab indexing consistent
        self.assertEqual(list(task.screenshots), [""])
        self.assertEqual(list(task.cookies), [""])
        self.assertEqual(list(task.scripts), [""])

    def test_parallel_calls_are_isolated(self):
        servicer = FakeDaemon(results=[_make_result("u1")])
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))

        client = WebchelaClient(target, max_concurrent=2)

        async def scenario():
            request = self._request()
            config = Config(env={})

            mcp = _fake_server(config, client, request)
            tools = await mcp.list_tools()
            names = {t.name for t in tools}
            self.assertIn("visit_pages", names)
            self.assertIn("get_daemon_load", names)

            task_a = build_task(request, urls=["https://a.test"],
                                cookies=["a=1"], browser_type="chrome",
                                geometry="", proxy="http://pa:1", instance_tab=1,
                                scripts=[], return_screenshots=False)
            task_b = build_task(request, urls=["https://b.test"],
                                cookies=["b=2"], browser_type="firefox",
                                geometry="", proxy="http://pb:2", instance_tab=2,
                                scripts=[], return_screenshots=False)

            results = await asyncio.gather(client.run_task(task_a), client.run_task(task_b))

            self.assertEqual(len(results[0]), 1)
            self.assertEqual(len(results[1]), 1)

        loop.run_until_complete(scenario())

        # Each call must have produced its own task with its own parameters.
        # Servicer records the order RunTask was invoked, which is not
        # deterministic across event loop iterations, so match by proxy.
        self.assertEqual(len(servicer.tasks), 2)
        by_proxy = {t.browser.proxy: t for t in servicer.tasks}
        self.assertEqual(set(by_proxy), {"http://pa:1", "http://pb:2"})
        self.assertEqual(list(by_proxy["http://pa:1"].cookies), ["", "a=1"])
        self.assertEqual(list(by_proxy["http://pb:2"].cookies), ["", "b=2"])
        self.assertEqual(by_proxy["http://pa:1"].browser.type, "chrome")
        self.assertEqual(by_proxy["http://pa:1"].browser.instance_tab, 1)
        self.assertEqual(by_proxy["http://pb:2"].browser.type, "firefox")
        self.assertEqual(by_proxy["http://pb:2"].browser.instance_tab, 2)

        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_visit_pages_with_fake_daemon(self):
        png = base64.b64encode(b"\x89PNG-fake-bytes").decode()
        servicer = FakeDaemon(results=[
            _make_result("u1", body="page body", screenshots=[png]),
        ])
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))

        client = WebchelaClient(target)

        async def scenario():
            config = Config(env={})
            mcp = _fake_server(config, client, self._request())

            result = await mcp.call_tool("visit_pages", {
                "urls": ["https://example.com"],
                "return_body": True,
                "return_screenshots": True,
                "max_body_chars": 100,
            })

            texts = [c.text for c in result if c.type == "text"]
            images = [c for c in result if c.type == "image"]

            self.assertEqual(len(texts), 1)
            self.assertIn("https://example.com", texts[0])
            self.assertIn("status_code: 200", texts[0])
            self.assertIn("page body", texts[0])
            self.assertIn("body_truncated: False", texts[0])

            self.assertEqual(len(images), 1)
            self.assertEqual(images[0].mimeType, "image/png")
            self.assertEqual(base64.b64decode(images[0].data), b"\x89PNG-fake-bytes")

        loop.run_until_complete(scenario())
        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_visit_pages_404_is_not_an_error(self):
        result = _make_result("u1")
        result.status_code = 404

        servicer = FakeDaemon(results=[result])
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))

        client = WebchelaClient(target)

        async def scenario():
            config = Config(env={})
            mcp = _fake_server(config, client, self._request())

            out = await mcp.call_tool("visit_pages", {
                "urls": ["https://missing.test"], "return_body": True,
            })

            texts = [c.text for c in out if c.type == "text"]
            self.assertEqual(len(texts), 1)
            self.assertIn("status_code: 404", texts[0])

        loop.run_until_complete(scenario())
        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_visit_pages_no_screenshots_message(self):
        servicer = FakeDaemon(results=[_make_result("u1", screenshots=[])])
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))

        client = WebchelaClient(target)

        async def scenario():
            config = Config(env={})
            mcp = _fake_server(config, client, self._request())

            out = await mcp.call_tool("visit_pages", {
                "urls": ["https://example.com"],
                "return_screenshots": True, "return_body": False,
            })

            texts = [c.text for c in out if c.type == "text"]
            self.assertEqual(len(texts), 1)
            self.assertIn("screenshots: none captured", texts[0])
        loop.run_until_complete(scenario())
        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()

    def test_body_truncation(self):
        body, truncated = truncate_body("a" * 100, 10)
        self.assertEqual(body, "a" * 10)
        self.assertTrue(truncated)

        body, truncated = truncate_body("short", 100)
        self.assertEqual(body, "short")
        self.assertFalse(truncated)

    def test_format_summary_fields(self):
        result = _make_result("u1")
        text = format_summary(result, "BODY", True)
        self.assertIn("url: https://example.com", text)
        self.assertIn("title: Example", text)
        self.assertIn("status_code: 200", text)
        self.assertIn("content_type: text/html", text)
        self.assertIn("body_truncated: True", text)
        self.assertIn("BODY", text)


class DaemonLoadToolTest(unittest.TestCase):
    def test_get_daemon_load_tool(self):
        servicer = FakeDaemon()
        loop = asyncio.new_event_loop()
        server, target = loop.run_until_complete(_start_server(servicer))

        client = WebchelaClient(target)

        async def scenario():
            config = Config(env={})
            mcp = _fake_server(config, client, webchela_pb2.Task())

            out = await mcp.call_tool("get_daemon_load", {})
            self.assertEqual(len(out), 1)
            self.assertIn('"cpu_load": 42', out[0].text)
            self.assertIn('"score": 7', out[0].text)

        loop.run_until_complete(scenario())
        loop.run_until_complete(client.close())
        loop.run_until_complete(server.stop(0))
        loop.close()


if __name__ == "__main__":
    unittest.main()
