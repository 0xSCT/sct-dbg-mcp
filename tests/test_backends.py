import asyncio
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from sct_dbg_mcp import gdb, lldb
from sct_dbg_mcp.session import DebuggerError


class Programs(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.program = str(Path(folder.name) / "debug target")
        source = Path(__file__).with_name("fixture.c")
        subprocess.run(
            ["cc", "-g", "-O0", source, "-o", cls.program], check=True
        )


class BackendCases:
    async def start(self, *args):
        session = await self.backend.start(self.path, self.program, list(args))
        self.addAsyncCleanup(session.close)
        return session

    async def test_arguments_and_output(self):
        session = await self.start("two words", "", "$HOME", "a'b")
        reply = await session.command("run", 10)
        self.assertEqual(reply["state"], "exited")
        for word in ("two words", "", "$HOME", "a'b"):
            self.assertIn(f"arg=[{word}]", reply["program_output"])
        self.assertIn("answer=42", reply["program_output"])
        self.assertNotIn("answer=42", reply.get("output", ""))

    async def test_stack_and_recovery(self):
        session = await self.start()
        with self.assertRaises(DebuggerError):
            await session.command("no-such-debugger-command", 5)
        await session.command(self.breakpoint, 5)
        stopped = await session.command("run", 10)
        self.assertEqual(stopped["state"], "stopped")
        trace = await session.command("bt", 5)
        self.assertIn("twice", trace["output"])
        self.assertIn("main", trace["output"])
        self.assertIn("21", (await session.command(self.local, 5))["output"])
        done = await session.command("continue", 10)
        self.assertIn("answer=42", done["program_output"])

    async def test_sequence_waits_for_breakpoint_and_step(self):
        session = await self.start()
        commands = [self.main_break, "run", "next", "print argc"]
        reply = await session.command("\n".join(commands), 15)
        self.assertEqual(reply["state"], "stopped")
        self.assertEqual(reply["session_id"], session.id)
        self.assertFalse(reply["timed_out"])
        steps = reply["results"]
        self.assertEqual([step["command"] for step in steps], commands)
        self.assertEqual(steps[1]["state"], "stopped")
        self.assertEqual(steps[2]["state"], "stopped")
        self.assertEqual(steps[3]["output"].split()[-1], "1")
        self.assertNotIn("results", await session.command("bt", 5))

    async def test_error_keeps_earlier_results_and_skips_run(self):
        session = await self.start()
        reply = await session.command("help run\nno-such-command\nrun", 5)
        first, failed = reply["results"]
        self.assertIn("run", first["output"].lower())
        self.assertEqual(failed["command"], "no-such-command")
        self.assertIn("no-such-command", failed["error"])
        self.assertEqual(reply["state"], "ready")
        self.assertEqual((await session.command("run", 10))["state"], "exited")

    async def test_exit_stops_before_next_command(self):
        session = await self.start()
        reply = await session.command("run\nrun", 10)
        (only,) = reply["results"]
        self.assertEqual(only["state"], "exited")
        self.assertIn("answer=42", only["program_output"])
        self.assertEqual(reply["state"], "exited")
        restarted = await session.command(
            f"{self.breakpoint}\nrun\n{self.local}\ncontinue\nrun", 10
        )
        _, stopped, local, exited = restarted["results"]
        self.assertEqual(stopped["state"], "stopped")
        self.assertEqual(local["output"].split()[-1], "21")
        self.assertNotIn("program_output", local)
        self.assertIn("answer=42", exited["program_output"])

    async def test_timeout_does_not_queue_remaining_commands(self):
        session = await self.start("wait")
        reply = await session.command("help run\nrun\ncontinue", 1)
        first, pending = reply["results"]
        self.assertFalse(first["timed_out"])
        self.assertTrue(pending["sent"])
        self.assertTrue(pending["timed_out"])
        self.assertTrue(reply["timed_out"])
        self.assertEqual(reply["state"], "running")
        self.assertEqual((await session.interrupt(5))["state"], "stopped")
        self.assertIn("main", (await session.command("bt", 5))["output"])

    async def test_interrupt_does_not_resume_a_sequence(self):
        session = await self.start("wait")
        task = asyncio.create_task(session.command("run\ncontinue", 10))
        async with asyncio.timeout(5):
            while session.state != "running":
                await asyncio.sleep(0.01)
            await session.interrupt(3)
            reply = await task
        self.assertEqual(reply["state"], "stopped")
        self.assertEqual([r["command"] for r in reply["results"]], ["run"])

    async def test_crash_is_a_stop(self):
        session = await self.start("crash")
        reply = await session.command("run", 10)
        self.assertEqual(reply["state"], "stopped")
        self.assertRegex(str(reply), "SIGSEGV|EXC_BAD_ACCESS")

    async def test_drain_large_output(self):
        session = await self.start("large")
        reply = await session.command("run", 10)
        self.assertEqual(reply["state"], "exited")
        self.assertTrue(reply["truncated"])
        self.assertEqual(len(reply["program_output"]), 30_000)

    async def test_late_stop_is_delivered_once(self):
        session = await self.start("late")
        run = await session.command("run", 1)
        self.assertTrue(run["timed_out"])
        after = await session.command("help run", 5)
        self.assertTrue(after["sent"])
        self.assertEqual(after["state"], "exited")
        self.assertIn("finished waiting", after["program_output"])
        again = await session.command("help run", 5)
        self.assertNotIn("program_output", again)

    async def test_timeout_interrupt_and_close(self):
        session = await self.start("wait")
        run = await session.command("run", 1)
        self.assertEqual(run["state"], "running")
        pid = int(run["program_output"].splitlines()[0].split("=")[1])
        pending = await session.command("bt", 1)
        self.assertFalse(pending["sent"])
        self.assertTrue(pending["timed_out"])
        pause = await session.interrupt(5)
        self.assertEqual(pause["state"], "stopped")
        self.assertIn("main", (await session.command("bt", 5))["output"])
        await session.close()
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_interrupt_busy_output_and_join_both_closers(self):
        session = await self.start("stream")
        run = asyncio.create_task(session.command("run", 10))
        async with asyncio.timeout(5):
            while not session.truncated:
                await asyncio.sleep(0.01)
            pause = await session.interrupt(3)
            self.assertEqual(pause["state"], "stopped")
            self.assertTrue((await run)["truncated"])

        async def close():
            await session.close()
            self.assertIsNotNone(session.proc.returncode)

        await asyncio.gather(close(), close())

    async def test_cancel_running_call(self):
        session = await self.start("wait")
        task = asyncio.create_task(session.command("run", 15))
        async with asyncio.timeout(10):
            while session.state != "running":
                await asyncio.sleep(0.01)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(session.alive)


@unittest.skipUnless(shutil.which("gdb"), "GDB not installed")
class GDBTests(BackendCases, Programs):
    path = shutil.which("gdb")
    backend = gdb
    breakpoint = "break twice"
    main_break = "break main"
    local = "print number"


@unittest.skipUnless(shutil.which("lldb"), "LLDB not installed")
class LLDBTests(BackendCases, Programs):
    path = shutil.which("lldb")
    backend = lldb
    breakpoint = "breakpoint set --name twice"
    main_break = "breakpoint set --name main"
    local = "frame variable number"
