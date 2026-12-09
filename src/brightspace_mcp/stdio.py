"""Run MCP over POSIX pipes without worker threads for standard I/O."""

import asyncio
import os
import stat
import sys

from mcp.server.stdio import stdio_server


class PipeOutput:
    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer

    async def write(self, data: str) -> None:
        self.writer.write(data.encode("utf-8"))

    async def flush(self) -> None:
        await self.writer.drain()


def uses_posix_pipes() -> bool:
    return os.name == "posix" and all(
        stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode) for stream in (sys.stdin, sys.stdout)
    )


async def run_stdio(server) -> None:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=1024 * 1024)
    stdin, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
    try:
        stdout, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, sys.stdout.buffer)
        try:
            writer = asyncio.StreamWriter(stdout, protocol, None, loop)
            lines = (line.decode("utf-8", errors="replace") async for line in reader)
            async with stdio_server(stdin=lines, stdout=PipeOutput(writer)) as (incoming, outgoing):
                await server.run(incoming, outgoing, server.create_initialization_options())
        finally:
            stdout.close()
    finally:
        stdin.close()
