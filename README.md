# SCT Debugger MCP Server

![Version](https://img.shields.io/badge/version-0.1.0-blue)
![Python](https://img.shields.io/badge/python-3.14%2B-3776AB)
![License](https://img.shields.io/badge/license-SCT--PL-green)

Local GDB and LLDB sessions over MCP stdio. Linux and macOS.

## Install

Install GDB or a Python-enabled LLDB. From the project root:

```bash
export PYENV_ROOT="$HOME/.pyenv"
[[ -d $PYENV_ROOT/bin ]] && export PATH="$PYENV_ROOT/bin:$PATH"
eval "$(pyenv init -)"
pyenv shell 3.14.3
python -m venv .venv
.venv/bin/python -m pip install .
```

Replace `/path/to` below with the absolute project directory.

### OpenCode v2 · `opencode.json`

```json
{
  "mcp": {
    "servers": {
      "sct-dbg": {
        "type": "local",
        "command": ["/path/to/.venv/bin/sct-dbg-mcp"]
      }
    }
  }
}
```

### Oh My Pi · `.omp/mcp.json`

```json
{
  "mcpServers": {
    "sct-dbg": {
      "type": "stdio",
      "command": "/path/to/.venv/bin/sct-dbg-mcp"
    }
  }
}
```

## Use

Ask your agent to load a trusted debug build, break at `main`, run it,
show the stack and close the session.

- `debugger_status`: available debuggers and active sessions.
- `debugger_start`: optional `program`, quoted `args` and `debugger`.
  Auto prefers GDB on Linux and LLDB on macOS. Save `session_id`.
- `debugger_command`: one native command per call. A timeout leaves the
  target running. Check `sent` before retrying.
- `debugger_interrupt`: pause a running target.
- `debugger_terminate`: close the session and stop its launched program.

Use `debugger://sessions` for live state. Cancelling an active command
closes its session. Debugger init files are disabled.

Keep tool approval enabled. Debugger commands can run code as your user.

## Test

Requires a C compiler. Uninstalled debuggers skip their live tests.

```bash
.venv/bin/python -W error -m unittest discover -s tests -v
```

## Author

Blue DeviL // SCT

## License

SCT-PL
