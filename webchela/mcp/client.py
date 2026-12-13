import asyncio
import logging

import grpc

import webchela.core.protobuf.webchela_pb2 as webchela_pb2
import webchela.core.protobuf.webchela_pb2_grpc as webchela_pb2_grpc


logger = logging.getLogger("webchela.mcp")


class WebchelaClientError(Exception):
    pass


class QueueTimeoutError(WebchelaClientError):
    pass


class StreamInterruptedError(WebchelaClientError):
    pass


class WebchelaClient:
    """Async gRPC client for the webchela daemon.

    RunTask streams Chunk messages: consecutive chunks of one Result share
    the same buffer until a chunk with end=True arrives (see browser.py
    result serialization). This client reassembles the stream back into
    Result objects and bounds task concurrency with a semaphore so agents
    cannot overload the daemon.
    """

    def __init__(self, target, task_timeout=300.0, max_concurrent=2, queue_timeout=30.0):
        self._target = target
        self._task_timeout = task_timeout
        self._queue_timeout = queue_timeout
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._channel = None
        self._stub = None
        self._lock = asyncio.Lock()

    async def _get_stub(self):
        async with self._lock:
            if self._stub is None:
                self._channel = grpc.aio.insecure_channel(self._target)
                self._stub = webchela_pb2_grpc.ServerStub(self._channel)
            return self._stub

    async def close(self):
        async with self._lock:
            if self._channel is not None:
                await self._channel.close()
                self._channel = None
                self._stub = None

    async def get_load(self):
        stub = await self._get_stub()

        try:
            return await stub.GetLoad(webchela_pb2.Empty(), timeout=self._task_timeout)
        except grpc.aio.AioRpcError as e:
            raise WebchelaClientError(
                "GetLoad failed: {} {}".format(e.code().name, e.details()))

    async def run_task(self, task):
        try:
            async with asyncio.timeout(self._queue_timeout):
                async with self._semaphore:
                    return await self._run_task_inner(task)
        except TimeoutError:
            raise QueueTimeoutError(
                "no free task slot within {}s (max_concurrent reached)".format(self._queue_timeout))

    async def _run_task_inner(self, task):
        stub = await self._get_stub()

        logger.info("Starting webchela task: {} url(s)".format(len(task.urls)))

        results = []
        buffer = bytearray()
        finalized = False

        try:
            stream = stub.RunTask(task, timeout=self._task_timeout)

            async for chunk in stream:
                buffer.extend(chunk.chunk)

                if chunk.end:
                    results.append(webchela_pb2.Result.FromString(bytes(buffer)))
                    buffer = bytearray()
                    finalized = True

        except asyncio.TimeoutError:
            raise WebchelaClientError(
                "webchela task timed out after {}s".format(self._task_timeout))

        except grpc.aio.AioRpcError as e:
            raise WebchelaClientError(
                "webchela task failed: {} {}".format(e.code().name, e.details()))

        if not finalized or buffer:
            raise StreamInterruptedError(
                "webchela task stream ended before the last result was finalized")

        logger.info("webchela task finished: {} result(s)".format(len(results)))

        return results
