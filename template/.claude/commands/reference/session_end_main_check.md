---
disable-model-invocation: true
---

# /session_end step 7c: main check

Fetch the state first: `git fetch -q origin main-check-state`. Then:
- Print this session's open rows: `python3 .claude/scripts/main_check.py --rows --session <value>`, once for each `Claude-Session` value this session's commits carry, because a session that gains a remote link mid-way signs with its id before it and its link after. Each row names its `pass`: `range` (a land's selection) or `full`. Fix or hand off each row (`change_control` §A red on main).
- Print what `python3 .claude/scripts/main_check.py --status` prints, the health line. It prints nothing when `main` is checked and current.
- When either of these names something the owner must act on, print one owner line: the open row count (`main_check.py --rows`, no `--session`) and the health line. Print nothing otherwise.
