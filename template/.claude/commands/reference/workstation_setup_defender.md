---
disable-model-invocation: true
---

# `/workstation_setup` — Defender exclusions (Windows)

Read at `/workstation_setup` Phase 1 on Windows. Entrypoint: [`../workstation_setup.md`](../workstation_setup.md).

Defender scans a file each time a process opens it, and the harness opens these data folders many times a
second: the machine-slot locks every queued run polls (`tools/machine_slots.py`), the per-event captures
the codex proxy writes for each job (`tools/job_proxy.py`), and the session transcripts under `~/.claude/projects` that every
session appends to. Exclude those folders and nothing wider: Temp and every process hold code that runs.

1. `~/.claude/defender_exclusions.json` from an earlier run maps every path to `true` → PROVISIONED, no prompt.
2. Otherwise tell the owner a UAC prompt is coming, then run, with `<home>` and `<repo>` as absolute Windows paths:
   `powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','<repo>\.claude\scripts\defender_exclusions.ps1','-Result','<home>\.claude\defender_exclusions.json','-Paths','<home>\.claude\.harness_slots;<home>\.local\state\claude-code-proxy\traffic;<home>\.claude\projects'"`.
   Every path `true` → PROVISIONED. A declined prompt, or another antivirus in Defender's place → DEGRADED,
   naming it. An `error` key → FAILED, quoting it.
