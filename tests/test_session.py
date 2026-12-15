import asyncio
import unittest

from sct_dbg_mcp.gdb import GDB
from sct_dbg_mcp.lldb import LLDB
from sct_dbg_mcp.server import choose
from sct_dbg_mcp.session import DebuggerError, parse_args


class Inputs(unittest.TestCase):
    def test_argument_boundaries(self):
        self.assertEqual(parse_args('"two words" ""'), ["two words", ""])
        for value in ('"bad', "bad\narg", "bad\rarg", "bad\0arg"):
            with self.subTest(value=value), self.assertRaises(DebuggerError):
                parse_args(value)

    def test_platform_and_explicit_selection(self):
        both = {"gdb": {"path": "/gdb"}, "lldb": {"path": "/lldb"}}
        self.assertEqual(choose("auto", both, "darwin"), "lldb")
        self.assertEqual(choose("auto", both, "linux"), "gdb")
        both["lldb"] = {"problem": "no scripting"}
        self.assertEqual(choose("auto", both, "darwin"), "gdb")
        with self.assertRaisesRegex(DebuggerError, "no scripting"):
            choose("lldb", both, "linux")
        both["gdb"] = {"problem": "not installed"}
        with self.assertRaises(DebuggerError):
            choose("auto", both, "linux")


class EventTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = LLDB(None)

    async def test_lldb_events_preserve_late_stop_and_bound_streams(self):
        session = self.session
        session.receive(b'{"state":"running","done":true}')
        session.receive(b'{"program_output":"' + b"x" * 35000 + b'"}')
        self.assertFalse(session.idle.is_set())
        session.receive(b'{"state":"stopped","reason":"breakpoint"}')
        result = await session.interrupt(1)
        self.assertEqual(result["reason"], "breakpoint")
        self.assertEqual(result["program_output"], "x" * 30000)
        self.assertTrue(result["truncated"])
        again = await session.interrupt(1)
        self.assertNotIn("program_output", again)
        self.assertNotIn("truncated", again)

    async def test_oversized_mi_records_keep_completion_and_next_reply(self):
        session = GDB(None)
        stream = asyncio.StreamReader(limit=40_000)
        large = b"y" * 100_000
        stream.feed_data(b'~"' + large + b'"\n')
        stream.feed_data(b'5^done,value="' + large + b'"\n6^done\n')
        session.pending = True
        session.machine_command = True
        session.token = 5
        for _ in range(2):
            session.receive(await session.read_record(stream))
        result = await session.interrupt(1)
        self.assertTrue(result["truncated"])
        self.assertEqual(result["output"], "y" * 30_000)
        self.assertTrue(session.idle.is_set())
        self.assertEqual(await session.read_record(stream), b"6^done\n")

    async def test_other_inferior_events_do_not_release_a_wait(self):
        session = GDB(None)
        for line in (
            b'=thread-group-started,id="i1",pid="10"',
            b'=thread-created,id="1",group-id="i1"',
            b'=thread-group-started,id="i2",pid="20"',
            b'=thread-created,id="2",group-id="i2"',
            b'=thread-selected,id="1"',
            b'*running,thread-id="1"',
            b'*stopped,reason="breakpoint-hit",thread-id="2"',
            b'=thread-group-exited,id="i2"',
            b'*stopped,reason="exited-normally"',
        ):
            session.receive(line)
        self.assertEqual(session.state, "running")
        self.assertFalse(session.idle.is_set())
        session.receive(b'*stopped,reason="breakpoint-hit",thread-id="1"')
        self.assertEqual(session.state, "stopped")

    async def test_cancel_queued_command_leaves_running_session_alone(self):
        session = self.session
        async with session.lock:
            task = asyncio.create_task(session.command("bt", 5))
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(session.closed)
