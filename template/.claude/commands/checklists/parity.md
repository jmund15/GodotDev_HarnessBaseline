---
description: Check OLD-versus-NEW behavior parity over a refactor or a retired file. Skip diffs that only add code.
---

# Shared Parity Checklist
<!-- Used by: /pr_ready (the `parity` seat), /review_pr (its code-review seat), /session_audit §1.5b. One home for the `parity` mandate key. -->

## Mandate

Mandate (`parity`): diff OLD vs NEW per changed method, each changed configuration entry (a hook registration and its arguments, a dispatcher's chain member, a config key, a settings value) and each deleted or gutted file the deletion list names (`tools/deleted_origins.py`). Flag every dropped/weakened branch, stub, `TODO`, `// deferred`, removed validation, or silently-changed default as **critical** (`critical:true`, `minRigor` light). Quote old vs new verbatim with file:line. A dropped function the owner uses or asked for is an owner finding ([`orchestrator_action_protocol.md`](../agents/orchestrator_action_protocol.md) Step 4's scope rule holds the class): raise it as an ASK, never standing in a plan row, a usage count or a folder-wide delete rule for the owner's words. Return a JSON findings array (`{agent, action, category, critical, file, description, old, new, rationale}`). This is audit-shape line-precision work — read OLD AND NEW.

## Retired-code procedure

For each deleted or gutted file the deletion list names (`python3 .claude/tools/deleted_origins.py <base>..<head>`, or `<base>.. --paths <path>` for an uncommitted deletion) and each session-changed file in its directory, enumerate parity:

1. Read the file at the base revision (`git show <base>:./<path>`).
2. List its public surface: `[Export]` fields, public methods, lifecycle hooks (`OnEnter`/`OnExit`/`OnProcessFrame`/`_Ready`/etc.), event subscriptions, side effects (Engine state, BB writes, signals emitted), and each configuration entry it registered.
3. Read why it exists: the origin commit and body on the deletion list, its full history across renames (`git log --follow -- <path>`), a publish commit's `Source:` hash into the authoring repo, and any plan or vault design its commits cite.
4. For each item, verify the replacement either:
   - **Reproduces** the behavior (point at the new line that does it), OR
   - **Explicitly notes removal** in a comment, docstring, or PR description.

Any retired surface item NOT accounted for is a critical finding. Examples:
- Old `MenuOpenState.OnEnter` instantiated `SlowMotionController`; new `OpenMenuState.OnEnter` doesn't.
- Old state resolved BB refs in `OnEnter`; new state did it in `OnInit` (silent semantic change).
