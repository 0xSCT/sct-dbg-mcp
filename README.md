# SCT Debugger MCP Server

![Version](https://img.shields.io/badge/version-0.2.1-blue)
![Python](https://img.shields.io/badge/python-3.14%2B-3776AB)
![License](https://img.shields.io/badge/license-SCT--PL-green)
![MCP](https://img.shields.io/badge/MCP-stdio-050505)

Local GDB and LLDB sessions over MCP stdio. Linux and macOS.

## Install

Install GDB or a Python-enabled LLDB. From the project root:

```bash
python -m pip install .
```

To install the wheel instead, replace the last command with:

```bash
python -m pip install dist/sct_dbg_mcp-0.2.1-py3-none-any.whl
```

I personally use pyenv, this is an optional part for you:

```bash
export PYENV_ROOT="$HOME/.pyenv"
[[ -d $PYENV_ROOT/bin ]] && export PATH="$PYENV_ROOT/bin:$PATH"
eval "$(pyenv init -)"
pyenv shell 3.14.3
python -m pip install .
```

### Wrapper for agent configs

Because I use different `pyenv` versions I have created a wrapper for
my mcp server. This is totally personal preference.

```sh
#!/usr/bin/env sh

set -e

# pyenv setup
export PYENV_ROOT="$HOME/.pyenv"
export PATH="$PYENV_ROOT/bin:$PATH"

eval "$(pyenv init -)"

# Select Python version
pyenv shell 3.14.3

exec sct-dbg-mcp
```

### OpenCode v2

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

### Oh-My-Pi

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

Optional

```json
{
  "mcpServers": {
    "sct-dbg-mcp": {
      "command": "sh",
      "args": ["-c", "/opt/scttools/mcp/sct-dbg-mcp/sct-run.sh"]
    }
  }
}
```

## How to use

Ask your agent to load a trusted debug build, break at `main`, run it,
show the stack and close the session.

- `debugger_status`: available debuggers and active sessions.
- `debugger_start`: optional `program`, quoted `args` and `debugger`.
  Auto prefers GDB on Linux and LLDB on macOS. Save `session_id`.
- `debugger_command`: run one command or up to 32 commands, one per line.
- `debugger_interrupt`: pause a running target.
- `debugger_terminate`: close the session and stop its launched program.

Pass a single `command` string with newline separators. For example:

```json
{
  "session_id": "your-session-id",
  "command": "break main\nrun\nnext\nprint argc"
}
```

For LLDB, use `breakpoint set --name main` as the first line. Both backends
wait for each command to finish or the target to stop before sending the next.
Use LF or CRLF. A final newline is fine. Blank commands, bare carriage returns
and NUL bytes reject the entire request before anything runs.

One command returns the usual reply. Sequences return an ordered `results`
list with each attempted command, its state and any output. An error, timeout,
interrupt or target exit stops the sequence. Check the last result for `error`,
`sent` and `timed_out` before retrying. Earlier commands are not rolled back.

`timeout` covers the whole call (default 10 seconds). A timeout does not pause
execution. If the target is still running, use `debugger_interrupt`.

Use `debugger://sessions` for live state. Cancelling an active command
closes its session. Debugger init files are disabled.

Keep tool approval enabled. Debugger commands can run code as your user.

## How to build

Run from the repository root (I am using python 3.14+):

```bash
python -m pip install build
python -m build
```

This creates a wheel (`.whl`) and a source archive (`.tar.gz`) in `dist/`.

## Test

Requires a C compiler. Uninstalled debuggers skip their live tests.

```bash
.venv/bin/python -W error -m unittest discover -s tests -v
```

## Author

Blue DeviL // SCT

## License

SCT-PL
