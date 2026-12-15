import asyncio
import json
import os
import shutil
import sys
import unittest
from pathlib import Path

from mcp import Client, StdioServerParameters
from test_backends import Programs

SERVER = StdioServerParameters(
    command=str(Path(sys.executable).with_name("sct-dbg-mcp")),
    env={"PYTHONWARNINGS": "error"},
)


async def call(client, name, **params):
    result = await client.call_tool(f"debugger_{name}", params)
    if result.is_error:
        raise AssertionError(result.content)
    return result.structured_content


class ServerTests(Programs):
    async def test_discovery_and_validation(self):
        async with Client(SERVER) as client:
            tools = (await client.list_tools()).tools
            self.assertEqual(
                {t.name for t in tools},
                {
                    f"debugger_{n}"
                    for n in (
                        "start",
                        "status",
                        "interrupt",
                        "command",
                        "terminate",
                    )
                },
            )
            status = await call(client, "status")
            self.assertEqual(status["version"], "0.1.0")
            self.assertEqual(status["sessions"], [])
            invalid = [
                ("start", {"program": self.program + ".missing"}),
                ("start", {"args": "no program"}),
                ("command", {"session_id": "gone", "command": "bt"}),
                ("command", {"session_id": "gone", "command": "bt\nrun"}),
                ("interrupt", {"session_id": "gone", "timeout": 0}),
            ]
            if not shutil.which("lldb") and sys.platform != "darwin":
                self.assertIn("problem", status["debuggers"]["lldb"])
                invalid.append(("start", {"debugger": "lldb"}))
            for name, params in invalid:
                with self.subTest(params=params):
                    result = await client.call_tool("debugger_" + name, params)
                    self.assertTrue(result.is_error)

    @unittest.skipUnless(
        shutil.which("gdb") or shutil.which("lldb"), "no debugger"
    )
    async def test_interrupt_during_command_and_independent_sessions(self):
        async with Client(SERVER) as client:
            info = await call(
                client, "start", program=self.program, args="wait"
            )
            sid = info["session_id"]
            for command in ("", "bt\nrun", "bt\r", "bt\0"):
                invalid = await client.call_tool(
                    "debugger_command", {"session_id": sid, "command": command}
                )
                self.assertTrue(invalid.is_error)
            second = await call(client, "start")
            other = second["session_id"]
            run = asyncio.create_task(
                call(
                    client, "command", session_id=sid, command="run", timeout=30
                )
            )
            async with asyncio.timeout(10):
                while True:
                    resource = await client.read_resource("debugger://sessions")
                    records = json.loads(resource.contents[0].text)
                    states = {s["session_id"]: s["state"] for s in records}
                    if states[sid] == "running":
                        break
                    await asyncio.sleep(0.01)
            self.assertEqual(states[other], "ready")
            await call(client, "command", session_id=other, command="help run")
            pause = await call(client, "interrupt", session_id=sid)
            self.assertEqual(pause["state"], "stopped")
            reply = await run
            self.assertEqual(reply["state"], "stopped")
            self.assertIn("pid=", reply["program_output"])
            for expected in (True, False):
                ended = await call(client, "terminate", session_id=sid)
                self.assertEqual(ended["closed"], expected)
            active = (await call(client, "status"))["sessions"]
            self.assertEqual([s["session_id"] for s in active], [other])

    @unittest.skipUnless(
        shutil.which("gdb") or shutil.which("lldb"), "no debugger"
    )
    async def test_disconnect_closes_timed_out_target(self):
        async with Client(SERVER) as client:
            info = await call(
                client, "start", program=self.program, args="wait"
            )
            reply = await call(
                client,
                "command",
                session_id=info["session_id"],
                command="run",
                timeout=1,
            )
            self.assertTrue(reply["timed_out"])
            self.assertEqual(reply["session_id"], info["session_id"])
            pid = int(reply["program_output"].splitlines()[0].split("=")[1])
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
