import asyncio
import codecs
import json
import os
import shlex
import signal
import tty
from asyncio.subprocess import PIPE, STDOUT

from pygdbmi.gdbmiparser import parse_response

from .session import LIMIT, DebuggerError, Session


class GDB(Session):
    kind = "gdb"
    token = 0
    terminal: int | None = None

    def __init__(self, program: str | None):
        super().__init__(program)
        self.threads: dict[str, str] = {}
        self.group = None

    async def read_record(self, stream: asyncio.StreamReader) -> bytes:
        # Drop oversized payloads without losing the command's completion token.
        prefix = b""
        while True:
            try:
                line = await stream.readuntil()
                break
            except asyncio.LimitOverrunError as exc:
                chunk = await stream.readexactly(exc.consumed)
                if not prefix:
                    prefix = chunk[: LIMIT + 2]
            except asyncio.IncompleteReadError as exc:
                return exc.partial
        if not prefix:
            return line
        self.truncated = True
        if prefix.startswith((b'~"', b'&"', b'@"')):
            return prefix.rstrip(b"\\") + b'"'
        return prefix.partition(b",")[0]

    def drain_terminal(self) -> None:
        if self.terminal is None:
            return
        for _ in range(16):
            try:
                data = os.read(self.terminal, 65536)
            except BlockingIOError:
                return
            if not data:
                return
            self.capture(self.decoder.decode(data), program=True)

    def receive(self, line: bytes) -> None:
        record = parse_response(line.decode(errors="replace").rstrip("\r\n"))
        kind, msg = record["type"], record["message"]
        payload = record["payload"]
        if kind in ("console", "log", "target") and payload:
            self.capture(payload, program=kind == "target")
        elif kind == "result" and record["token"] == self.token:
            if msg == "error":
                self.error = (payload or {}).get("msg", "GDB command failed")
            elif self.machine_command and payload:
                self.capture(json.dumps(payload))
            self.update(
                "running" if msg == "running" else self.state, done=True
            )
        elif kind == "notify":
            self.notify(msg, payload or {})

    def notify(self, msg: str, data: dict) -> None:
        ident = data.get("id")
        group = self.threads.get(data.get("thread-id"))
        if msg == "thread-group-started":
            self.group = ident
        elif msg == "thread-created":
            self.threads[ident] = data["group-id"]
        elif msg == "thread-exited":
            self.threads.pop(ident, None)
        elif msg == "thread-selected":
            self.group = self.threads.get(ident, self.group)
        elif msg == "thread-group-exited" and ident == self.group:
            self.drain_terminal()
            self.update("exited", reason="exited")
        elif group and group != self.group:
            return
        elif msg == "running":
            self.update("running")
        elif msg == "stopped":
            reason = data.get("reason", "")
            if reason.startswith("exited"):
                # The preceding group exit carries the process identity.
                return
            self.drain_terminal()
            self.update("stopped", reason=data.get("signal-name", reason))

    def send(self, command: str) -> None:
        self.token += 1
        self.machine_command = command.startswith("-")
        if not self.machine_command:
            text = json.dumps(command, ensure_ascii=False)
            command = f"-interpreter-exec console {text}"
        self.writer.write(f"{self.token}{command}\n".encode())

    def pause(self) -> None:
        self.proc.send_signal(signal.SIGINT)

    def quit(self) -> None:
        if self.state == "running":
            self.pause()
        self.writer.write(b"-gdb-exit\n")

    async def _shutdown(self) -> None:
        try:
            await super()._shutdown()
        finally:
            if self.terminal is not None:
                asyncio.get_running_loop().remove_reader(self.terminal)
                os.close(self.terminal)
                os.close(self.slave)
                self.terminal = None


async def start(path: str, program: str | None, argv: list[str]) -> GDB:
    session = GDB(program)
    session.proc = await asyncio.create_subprocess_exec(
        path,
        "--nx",
        "--quiet",
        "--interpreter=mi3",
        stdin=PIPE,
        stdout=PIPE,
        stderr=STDOUT,
        start_new_session=True,
        limit=256_000,
    )
    session.writer = session.proc.stdin
    session.reader = asyncio.create_task(session.listen(session.proc.stdout))
    try:
        session.terminal, session.slave = os.openpty()
        tty.setraw(session.slave)
        os.set_blocking(session.terminal, False)
        session.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        asyncio.get_running_loop().add_reader(
            session.terminal, session.drain_terminal
        )
        setup = [
            "-gdb-set pagination off",
            "-gdb-set confirm off",
            f"-inferior-tty-set {os.ttyname(session.slave)}",
        ]
        if program:
            setup.append(
                "-file-exec-and-symbols "
                + json.dumps(program, ensure_ascii=False)
            )
        if argv:
            setup.append(f"set args {shlex.join(argv)}")
        async with asyncio.timeout(10):
            for command in setup:
                await session.command(command, 10)
    except BaseException:
        await session.close()
        raise
    if session.pending:
        await session.close()
        raise DebuggerError("GDB startup timed out")
    return session
