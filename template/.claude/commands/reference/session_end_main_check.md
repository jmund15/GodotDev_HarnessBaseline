---
disable-model-invocation: true
---

# /session_end step 7c: main check

Fetch the state first: `git fetch -q origin main-check-state`. Then:
- Print this session's open rows: `python3 .claude/scripts/main_check.py --rows --session <the Claude-Session value this session's commits carry>`. Each row names its `pass`: `range` (a land's selection) or `full`. Fix or hand off each row (`change_control` §A red on main).
- Print the health line: `python3 .claude/scripts/main_check.py --status`. It prints nothing when `main` is checked and current, else one of:
  - no state branch: `main: never checked`;
  - unreadable state: `main: check state unreadable (<reason>)`;
  - end null past `liveUntil`: `main: check stopped at <stage>`;
  - no run live and either the last run ended with no verdict or the oldest unchecked commit is older than the last run's cap: `main: checked to <sha8>, <n> behind origin/main; last run <outcome>` (the cap, because a commit's date can precede its push by hours);
  - no full pass has proved any tip: `main: no full pass yet`;
  - the nightly full pass unended past its `liveUntil`: `main: full check stopped at <stage>`;
  - the last tip proved in full older than `main_check.FULL_STALE_S`, with commits past it: `main: full pass last proved <sha8> <hours>h ago, <n> behind origin/main` (a land proves only its range, so this lag is what no pass has checked across ranges);
  - an unreadable Linux source: `main: linux lanes unreadable (<reason>)`.
- Print the census line: `python3 .claude/tools/mechanism_census.py --line`. It is a fact line: the census's staleness or changed-item count, the code and test lines with their change, and each suite's last wall (main check, harness proofs, publish, C# gate; `<suite>: no record` where a suite has none).
- When any of these names something the owner must act on, print one owner line: the open row count (`main_check.py --rows`, no `--session`), the health line and the census line when it names a stale census or a changed item. Print nothing otherwise.
