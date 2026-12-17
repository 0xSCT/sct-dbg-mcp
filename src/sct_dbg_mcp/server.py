import asyncio
import json
import shutil
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Literal, TypedDict

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError

from . import gdb, lldb
from .session import (
    CommandReply,
    DebuggerError,
    Reply,
    Session,
    Snapshot,
    parse_args,
    single_line,
)

VERSION = version("sct-dbg-mcp")


class Backend(TypedDict, total=False):
    path: str
    version: str
    problem: str


class Status(TypedDict):
    version: str
    debuggers: dict[str, Backend]
    sessions: list[Snapshot]


class Termination(TypedDict):
    session_id: str
    closed: bool


def probe(name: str) -> Backend:
    def output(*cmd: str) -> list[str]:
        return subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
            errors="replace",
        ).stdout.splitlines()

    try:
        path = shutil.which(name)
        if not path and name == "lldb" and sys.platform == "darwin":
            path = next(iter(output("xcrun", "--find", name)), None)
        if not path:
            return Backend(problem=f"{name} not found on PATH")
        lines = output(path, "--version")
        if not lines:
            return Backend(problem=f"{name} did not return its version")
        if name == "lldb":
            check = output(
                path,
                "--no-lldbinit",
                "--batch",
                "-o",
                'script import lldb; print("sct-ready")',
            )
            if "sct-ready" not in check:
                return Backend(problem="LLDB Python scripting unavailable")
        return Backend(path=path, version=lines[0])
    except (subprocess.SubprocessError, OSError) as exc:
        return Backend(problem=f"Cannot start {name}: {exc}")


def choose(request: str, backends: dict[str, Backend], platform: str) -> str:
    order = ("lldb", "gdb") if platform == "darwin" else ("gdb", "lldb")
    for name in order if request == "auto" else (request,):
        if "path" in backends[name]:
            return name
    if request == "auto":
        raise DebuggerError("No usable debugger. Check debugger_status.")
    raise DebuggerError(backends[request]["problem"])


class Registry:
    def __init__(self, debuggers: dict[str, Backend]):
        self.debuggers = debuggers
        self.sessions: dict[str, Session] = {}

    def get(self, sid: str) -> Session:
        session = self.sessions.get(sid)
        if not session or not session.alive:
            raise ToolError(f"No active session {sid!r}")
        return session

    def snapshots(self) -> list[Snapshot]:
        expired = [
            s.id
            for s in self.sessions.values()
            if s.shutdown and s.shutdown.done()
        ]
        for sid in expired:
            del self.sessions[sid]
        return [s.snapshot() for s in self.sessions.values() if s.alive]

    @asynccontextmanager
    async def lifespan(self, server: MCPServer) -> AsyncIterator[Registry]:
        try:
            yield self
        finally:
            await asyncio.gather(*(s.close() for s in self.sessions.values()))


async def debugger_status(ctx: Context[Registry]) -> Status:
    """List installed debuggers, startup issues and active sessions."""
    registry = ctx.request_context.lifespan_context
    return Status(
        version=VERSION,
        debuggers=registry.debuggers,
        sessions=registry.snapshots(),
    )


async def debugger_start(
    ctx: Context[Registry],
    debugger: Literal["auto", "gdb", "lldb"] = "auto",
    program: str | None = None,
    args: str | None = None,
) -> Snapshot:
    """Open a session. Optionally load a program with POSIX-quoted arguments."""
    registry = ctx.request_context.lifespan_context
    try:
        argv = parse_args(args)
        if program is not None:
            file = Path(single_line(program, "Program path"))
            file = file.expanduser().resolve()
            if not file.is_file():
                raise ToolError(f"Program not found: {file}")
            program = str(file)
        elif args is not None:
            raise ToolError("Arguments require a program")
        kind = choose(debugger, registry.debuggers, sys.platform)
        backend = gdb if kind == "gdb" else lldb
        path = registry.debuggers[kind]["path"]
        session = await backend.start(path, program, argv)
    except TimeoutError as exc:
        raise ToolError("Debugger startup timed out") from exc
    except (DebuggerError, OSError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc
    registry.sessions[session.id] = session
    return session.snapshot()


async def debugger_command(
    ctx: Context[Registry], session_id: str, command: str, timeout: float = 10
) -> CommandReply:
    """Run one command or up to 32 newline-separated commands in order.

    One command returns its usual reply. Sequences return ordered results
    and stop on error, timeout, interrupt or target exit. The timeout
    (1-600 s) covers the entire call and does not pause a running target.
    """
    if not 1 <= timeout <= 600:
        raise ToolError("Timeout must be between 1 and 600 seconds")
    session = ctx.request_context.lifespan_context.get(session_id)
    try:
        return await session.command(command, timeout)
    except DebuggerError as exc:
        raise ToolError(str(exc)) from exc


async def debugger_interrupt(
    ctx: Context[Registry], session_id: str, timeout: float = 5
) -> Reply:
    """Pause a running target, even during another call. Wait 1-60 seconds."""
    if not 1 <= timeout <= 60:
        raise ToolError("Timeout must be between 1 and 60 seconds")
    session = ctx.request_context.lifespan_context.get(session_id)
    try:
        return await session.interrupt(timeout)
    except (DebuggerError, OSError) as exc:
        raise ToolError(str(exc)) from exc


async def debugger_terminate(
    ctx: Context[Registry], session_id: str
) -> Termination:
    """Close a session and terminate its launched program, if any."""
    sessions = ctx.request_context.lifespan_context.sessions
    session = sessions.get(session_id)
    closed = session is not None and not session.closed
    if session:
        await session.close()
        sessions.pop(session_id, None)
    return Termination(session_id=session_id, closed=closed)


def main() -> None:
    registry = Registry({name: probe(name) for name in ("gdb", "lldb")})
    mcp = MCPServer("sct-dbg-mcp", version=VERSION, lifespan=registry.lifespan)
    for tool in (
        debugger_status,
        debugger_start,
        debugger_command,
        debugger_interrupt,
        debugger_terminate,
    ):
        mcp.tool()(tool)

    @mcp.resource("debugger://sessions", mime_type="application/json")
    async def sessions() -> str:
        """Active debugger sessions and their current states."""
        return json.dumps(registry.snapshots())

    mcp.run()
