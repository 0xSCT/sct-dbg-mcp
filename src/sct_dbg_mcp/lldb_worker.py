"""Loaded by LLDB, never by the server's Python interpreter."""

import json
import os
import select
import socket

import lldb

RUNNING = {
    lldb.eStateRunning,
    lldb.eStateStepping,
    lldb.eStateLaunching,
    lldb.eStateAttaching,
}
STOPPED = {lldb.eStateStopped, lldb.eStateCrashed, lldb.eStateSuspended}
CONTINUING = {
    lldb.eReturnStatusSuccessContinuingResult,
    lldb.eReturnStatusSuccessContinuingNoResult,
}


def serve(fd):
    os.set_inheritable(fd, False)
    debugger = lldb.SBDebugger.Create(False)
    debugger.SetAsync(True)
    try:
        with socket.socket(fileno=fd) as channel:
            dispatch(debugger, channel)
    finally:
        lldb.SBDebugger.Destroy(debugger)


def dispatch(debugger, channel):
    interpreter = debugger.GetCommandInterpreter()
    listener = debugger.GetListener()
    event = lldb.SBEvent()
    running = False

    def emit(**data):
        channel.sendall(json.dumps(data).encode() + b"\n")

    def drain(process, selected, final=False):
        for read in (process.GetSTDOUT, process.GetSTDERR):
            chunks = 0
            while final or chunks < 4:
                data = read(8192)
                if not data:
                    break
                if selected:
                    emit(program_output=data)
                chunks += 1

    def execute(text):
        result = lldb.SBCommandReturnObject()
        interpreter.HandleCommand(text, result)
        return result

    buffer = b""
    while True:
        delay = 0
        for _ in range(8):
            if not listener.GetNextEvent(event):
                delay = 0.02 if running else 0.2
                break
            if not lldb.SBProcess.EventIsProcessEvent(event):
                continue
            process = lldb.SBProcess.GetProcessFromEvent(event)
            current = debugger.GetSelectedTarget().GetProcess()
            selected = current.GetUniqueID() == process.GetUniqueID()
            drain(process, selected)
            if not selected:
                continue
            if not event.GetType() & lldb.SBProcess.eBroadcastBitStateChanged:
                continue
            state = lldb.SBProcess.GetStateFromEvent(event)
            if state in RUNNING:
                running = True
                emit(state="running")
            elif state in STOPPED:
                if lldb.SBProcess.GetRestartedFromEvent(event):
                    continue
                running = False
                drain(process, True, final=True)
                status = execute("process status").GetOutput() or ""
                emit(
                    state="stopped",
                    output=status[:30000],
                    truncated=len(status) > 30000,
                    reason=process.GetSelectedThread().GetStopDescription(512)
                    or "stopped",
                )
            elif state in (lldb.eStateExited, lldb.eStateDetached):
                running = False
                drain(process, True, final=True)
                reason = (
                    "detached"
                    if state == lldb.eStateDetached
                    else f"exit status {process.GetExitStatus()}"
                )
                emit(state="exited", reason=reason)
        if not select.select([channel], [], [], delay)[0]:
            continue
        data = channel.recv(65536)
        if not data:
            return
        buffer += data
        while b"\n" in buffer:
            line, buffer = buffer.split(b"\n", 1)
            request = json.loads(line)
            if "program" in request:
                if request["program"]:
                    target = debugger.CreateTarget(request["program"])
                    if not target.IsValid():
                        emit(error="Cannot load program in LLDB", done=True)
                        continue
                    info = target.GetLaunchInfo()
                    info.SetArguments(request["argv"], False)
                    target.SetLaunchInfo(info)
                emit(done=True)
            elif "interrupt" in request:
                debugger.GetSelectedTarget().GetProcess().SendAsyncInterrupt()
            else:
                previous = (
                    debugger.GetSelectedTarget().GetProcess().GetUniqueID()
                )
                result = execute(request["command"])
                if not result.Succeeded():
                    emit(
                        error=(result.GetError() or "Command failed")[:30000],
                        done=True,
                    )
                    continue
                output = (result.GetOutput() or "") + (result.GetError() or "")
                reply = {
                    "done": True,
                    "output": output[:30000],
                    "truncated": len(output) > 30000,
                }
                process = debugger.GetSelectedTarget().GetProcess()
                # Launch can report command completion before its first event.
                launched = (
                    process.IsValid() and process.GetUniqueID() != previous
                )
                if (
                    launched
                    or result.GetStatus() in CONTINUING
                    or process.GetState() in RUNNING
                ):
                    running = True
                    reply["state"] = "running"
                emit(**reply)
