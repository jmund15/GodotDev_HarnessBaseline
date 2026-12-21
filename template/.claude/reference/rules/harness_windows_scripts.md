---
decision: it writes a Windows shell, PowerShell or workflow script, or a hook that rewrites a Bash command
reach:
  - path: .claude/scripts/**/*.ps1
  - path: .claude/scripts/**/*.sh
  - path: .claude/workflows/**
  - path: .claude/hooks/bash_backslash_fidelity.py
  - path: .claude/hooks/workflow_script_lf_guard.py
---

# Windows shell and script authoring

## Client-shell text fidelity on Windows

- A Workflow script under `.claude/**` is LF: write harness files as LF bytes (`write_bytes`), because Windows text mode writes CRLF and the permission handler rejects a CR while inlining `scriptPath`. `hooks/workflow_script_lf_guard.py` rewrites CRLF to LF before that read and notes the rewrite in `additionalContext`.
- A Bash command's backslashes reach the program as written, so write them once. Never double them in a hook or a tool: the client refuses a command a hook doubled, and a doubled path can make a delete hit the wrong file.
- Git Bash rewrites a `ref:path` operand with a slash before the colon (`origin/main:f`) into a Windows path list. `hooks/bash_backslash_fidelity.py` prefixes `MSYS_NO_PATHCONV=1` on a `git` or `gh` call in the Bash tool; a script sets it itself.

A script that exports `MSYS_NO_PATHCONV=1` resolves helper paths from `__file__` or
`pwd -W`, never from a `BASH_SOURCE`-derived dirname: Windows Python cannot open the `/c/...` spelling.

## PowerShell: a function's success stream IS its return value

`Write-Output` inside a value-returning function is folded into that value, so `$rc = Invoke-Thing ...`
becomes an array of banner strings plus the exit code and every `-ne 0` comparison is true. Use
`Write-Host` for anything a function prints for humans. Full case: `powershell_emit_pollutes_return_value.md`.

Two more that bite in the same files: `(if ...) + 1` parses clean and throws at runtime
(`powershell_statement_paren_gotcha.md`), and `-File` binding does **not** comma-split array
parameters — `-Scope A,B` arrives as one element, so split it yourself.

## A launcher script is not edited in place while detached runs execute it

Bash reads a running script by byte offset, so a size-changing edit makes every in-flight run resume mid-token and die, losing the output its shell held. Before editing a `.sh` launcher with live detached instances, edit a copy and point new dispatches at it, or stop the instances this session owns through `python3 .claude/tools/reap.py` and edit once they are gone. A launcher that calls `sc_reexec_snapshot` (`lib/sidecar_common.sh`) runs from a snapshot copy and sources `lib/sidecar_common.sh` whole, so this rule binds only scripts that run without a snapshot. Evidence: `gotcha_editing_shell_script_corrupts_running_instances`.
