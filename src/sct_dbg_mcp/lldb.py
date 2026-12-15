import asyncio
import json
import socket
from asyncio.subprocess import DEVNULL
from pathlib import Path

from .session import DebuggerError, Session


class LLDB(Session):
    kind = "lldb"

    def receive(self, line: bytes) -> None:
        event = json.loads(line)
        if "error" in event:
            self.error = event["error"]
        if "output" in event:
            self.capture(event["output"])
        if "program_output" in event:
            self.capture(event["program_output"], program=True)
        if event.get("truncated"):
            self.truncated = True
        self.update(
            event.get("state", self.state),
            event.get("done", False),
            event.get("reason", ""),
        )

    def send(self, command: str) -> None:
        self.writer.write(json.dumps({"command": command}).encode() + b"\n")

    def pause(self) -> None:
        self.writer.write(b'{"interrupt":true}\n')

    def quit(self) -> None:
        self.writer.close()


async def start(path: str, program: str | None, argv: list[str]) -> LLDB:
    session = LLDB(program)
    worker = Path(__file__).with_name("lldb_worker.py")
    host, child = socket.socketpair()
    with child:
        fd = child.fileno()
        script = (
            f"script import runpy; runpy.run_path({str(worker)!r})"
            f"['serve']({fd})"
        )
        stream, session.writer = await asyncio.open_connection(
            sock=host, limit=500_000
        )
        try:
            session.proc = await asyncio.create_subprocess_exec(
                path,
                "--no-lldbinit",
                "--batch",
                "-o",
                script,
                pass_fds=(fd,),
                start_new_session=True,
                stdin=DEVNULL,
                stdout=DEVNULL,
                stderr=DEVNULL,
            )
        except BaseException:
            session.writer.close()
            raise
    session.pending = True
    session.idle.clear()
    session.reader = asyncio.create_task(session.listen(stream))
    try:
        config = json.dumps({"program": program, "argv": argv})
        session.writer.write(config.encode() + b"\n")
        async with asyncio.timeout(15):
            await session.wait()
    except BaseException as exc:
        await session.close()
        if isinstance(exc, TimeoutError):
            raise DebuggerError("LLDB startup timed out") from exc
        raise
    return session
