# Changelog

This log follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
Versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.1] - 2026-12-17

### Added

- `debugger_command` accepts up to 32 newline-separated GDB or LLDB commands
  in one call. Sequences return ordered results and share one timeout.
- An error, timeout, interrupt or target exit stops the remaining commands.
  Single-command replies are unchanged.

## [0.2.0] - 2026-12-17

### Added

- PyPI classifiers, search keywords and links to the repository, issue tracker
  and changelog.
- Build instructions and a pyenv wrapper example.

### Changed

- `debugger_command` states that it accepts exactly one command per call.
- Invalid input now names the offending character and the fix, per parameter:
  `debugger_command` says to send one command per call, and `debugger_start`
  `program` and `args` say to use one line. Validation is unchanged.

### Fixed

- The optional Oh My Pi JSON example had a trailing comma.

## [0.1.0] - 2026-12-15

### Added

- Local GDB and LLDB sessions over MCP stdio for Linux and macOS.
- `debugger_start`, `debugger_command`, `debugger_interrupt`,
  `debugger_terminate` and `debugger_status` tools.
- A `debugger://sessions` resource for live session state.
