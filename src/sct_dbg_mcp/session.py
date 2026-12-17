import asyncio
import shlex
import uuid
from abc import ABC, abstractmethod
from typing import Literal, NotRequired, TypedDict

from anyio import CancelScope

LIMIT = 30_000
MAX_COMMANDS = 32

type State = Literal["ready", "running", "stopped", "exited"]


class Snapshot(TypedDict):
    session_id: str
    debugger: str
    state: State
    program: NotRequired[str]


class Outcome(TypedDict):
    state: State
    sent: bool
    timed_out: bool
    reason: NotRequired[str]
    output: NotRequired[str]
    program_output: NotRequired[str]
    truncated: NotRequired[bool]


class Reply(Outcome):
    session_id: str


class Step(Outcome):
    command: str
    error: NotRequired[str]


class CommandReply(Reply):
    results: NotRequired[list[Step]]


class DebuggerError(Exception):
    """An actionable failure to report to the caller."""


def single_line(text: str, subject: str = "Command") -> str:
    if not text.strip():
        raise DebuggerError(f"Expected a nonempty {subject.lower()} line")
    if "\0" in text:
        raise DebuggerError(f"{subject} contains NUL. Remove the NUL byte")
    for char, name in (("\n", "line feed"), ("\r", "carriage return")):
        if char in text:
            raise DebuggerError(
                f"{subject} contains {name}. Put it on one line"
            )
    return text


def command_lines(text: str) -> list[str]:
    text = text.replace("\r\n", "\n").removesuffix("\n")
    lines = text.split("\n", MAX_COMMANDS)
    if len(lines) > MAX_COMMANDS:
        raise DebuggerError(f"Send at most {MAX_COMMANDS} commands per call")
    for line in lines:
        single_line(line)
    return lines


def parse_args(args: str | None) -> list[str]:
    if not args:
        return []
    try:
        return shlex.split(single_line(args, "Argument list"))
    except ValueError as exc:
        raise DebuggerError(f"Invalid arguments: {exc}") from exc


class Session(ABC):
    kind: str

    def __init__(self, program: str | None):
        self.id = uuid.uuid4().hex
        self.program = program
        self.state: State = "ready"
        self.lock = asyncio.Lock()
        self.idle = asyncio.Event()
        self.idle.set()
        self.shutdown: asyncio.Task | None = None
        self.pending = False
        self._stop_sequence = False
        self.reason = ""
        self.error = ""
        self.failure = ""
        self.output = ""
        self.program_output = ""
        self.truncated = False
        self.proc: asyncio.subprocess.Process
        self.writer: asyncio.StreamWriter
        self.reader: asyncio.Task | None = None

    @property
    def closed(self) -> bool:
        return self.shutdown is not None

    @property
    def alive(self) -> bool:
        return (
            not self.closed
            and not self.failure
            and self.proc.returncode is None
        )

    def snapshot(self) -> Snapshot:
        info = Snapshot(
            session_id=self.id, debugger=self.kind, state=self.state
        )
        if self.program:
            info["program"] = self.program
        return info

    def capture(self, text: str, *, program: bool = False) -> None:
        current = self.program_output if program else self.output
        space = LIMIT - len(current)
        if len(text) > space:
            self.truncated = True
        if space:
            if program:
                self.program_output += text[:space]
            else:
                self.output += text[:space]

    def update(
        self, state: State, done: bool = False, reason: str = ""
    ) -> None:
        if state == "exited" and self.state != "exited":
            self._stop_sequence = True
        self.state = state
        if reason or state == "running":
            self.reason = reason
        if done:
            self.pending = False
        if self.pending or state == "running":
            self.idle.clear()
        else:
            self.idle.set()

    async def read_record(self, stream: asyncio.StreamReader) -> bytes:
        return await stream.readline()

    async def listen(self, stream: asyncio.StreamReader) -> None:
        try:
            while line := await self.read_record(stream):
                self.receive(line)
        except (ValueError, OSError, KeyError, IndexError) as exc:
            self.failure = f"{self.kind} communication error: {exc}"
        finally:
            self.failure = self.failure or f"{self.kind} exited"
            self.idle.set()
            if not self.closed:
                self.reader = None
                await self.close()

    @abstractmethod
    def receive(self, line: bytes) -> None: ...

    @abstractmethod
    def send(self, command: str) -> None: ...

    @abstractmethod
    def pause(self) -> None: ...

    @abstractmethod
    def quit(self) -> None: ...

    async def wait(self) -> None:
        await self.idle.wait()
        if self.closed or self.failure:
            raise DebuggerError(self.failure or "Session closed")
        if self.error:
            message, self.error = self.error, ""
            self.output = ""
            raise DebuggerError(message)

    def _details(self, reply: Outcome, consume: bool) -> None:
        if self.reason:
            reply["reason"] = self.reason
        if consume:
            if self.output:
                reply["output"], self.output = self.output, ""
            if self.program_output:
                reply["program_output"], self.program_output = (
                    self.program_output,
                    "",
                )
            if self.truncated:
                reply["truncated"], self.truncated = True, False

    def result(
        self, sent: bool, timed_out: bool, consume: bool
    ) -> CommandReply:
        reply = CommandReply(
            session_id=self.id, state=self.state, sent=sent, timed_out=timed_out
        )
        self._details(reply, consume)
        return reply

    async def command(self, command: str, timeout: float) -> CommandReply:
        lines = command_lines(command)
        steps: list[Step] | None = [] if len(lines) > 1 else None
        line = lines[0]
        sent = owned = timed_out = False
        error = None
        try:
            async with asyncio.timeout(timeout), self.lock:
                owned = True
                await self.wait()
                self._stop_sequence = False
                for line in lines:
                    sent = False
                    self.pending = True
                    self.idle.clear()
                    self.send(line)
                    sent = True
                    await self.writer.drain()
                    await self.wait()
                    if steps is None:
                        break
                    step = Step(
                        command=line,
                        state=self.state,
                        sent=True,
                        timed_out=False,
                    )
                    self._details(step, True)
                    steps.append(step)
                    if self._stop_sequence:
                        break
        except TimeoutError:
            timed_out = True
        except asyncio.CancelledError:
            if sent:
                await self.close()
            raise
        except OSError as exc:
            await self.close()
            error = f"Lost connection to {self.kind}"
            if steps is None:
                raise DebuggerError(error) from exc
        except DebuggerError as exc:
            if steps is None:
                raise
            error = str(exc)

        if steps is None:
            return self.result(sent, timed_out, owned)
        if timed_out or error is not None:
            step = Step(
                command=line, state=self.state, sent=sent, timed_out=timed_out
            )
            if error is not None:
                step["error"] = error
            self._details(step, owned)
            steps.append(step)
        reply = self.result(steps[0]["sent"], timed_out, False)
        reply["results"] = steps
        return reply

    async def interrupt(self, timeout: float) -> Reply:
        sent = self.state == "running"
        if sent:
            self.pause()
            self._stop_sequence = True
            try:
                async with asyncio.timeout(timeout):
                    await self.idle.wait()
            except TimeoutError:
                return self.result(True, True, not self.lock.locked())
        if self.closed or self.failure:
            raise DebuggerError(self.failure or "Session closed")
        return self.result(sent, False, not self.lock.locked())

    async def close(self) -> None:
        if self.shutdown is None:
            self.idle.set()
            self.shutdown = asyncio.create_task(self._shutdown())
        with CancelScope(shield=True):
            await asyncio.shield(self.shutdown)

    async def _shutdown(self) -> None:
        try:
            if self.proc.returncode is None:
                try:
                    self.quit()
                except (
                    BrokenPipeError,
                    ConnectionResetError,
                    ProcessLookupError,
                ):
                    pass
                try:
                    async with asyncio.timeout(2):
                        await self.proc.wait()
                except TimeoutError:
                    self.proc.kill()
                    await self.proc.wait()
        finally:
            self.writer.close()
            if self.reader:
                self.reader.cancel()
                await asyncio.gather(self.reader, return_exceptions=True)
