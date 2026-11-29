#!/usr/bin/env bash
# CLAUDE_CODE_SHELL_PREFIX for a bench arm: the CLI hands every command it spawns (Bash tool, hooks, MCP
# servers) here as one shell string. Git Bash's nice maps to the Windows below-normal priority class and
# children inherit it, so the arm's local work yields to interactive sessions while the CLI keeps its own
# priority and the model's API time stays free of machine load.
# A hook command is the exception and keeps the caller's priority. A hook sits on the per-tool-call control
# path, and below-normal it is starved whenever normal-priority work fills the CPUs: measured 2026-11-28,
# one command at one moment ran 0.19-0.41 s at normal priority and 29-66 s below it under 24 normal-priority
# spinners, which is the 10-22 s per-tool-call stall that voided bench cells (worklog wl-stall).
# The CLI's class in an arm is normal, so its hooks run normal; a lower caller's hook keeps that lower class.
# nice is relative and Git Bash reads a below-normal caller as nice 8, where +10 lands on idle; so the work
# moves to nice 10 (below normal) from any higher-priority caller and keeps a lower caller's priority.
case "$1" in
  *.claude/hooks/*|*.claude\\hooks\\*) exec bash -c "$1" ;;
esac
n=$(nice)
exec nice -n $(( n < 10 ? 10 - n : 0 )) bash -c "$1"
