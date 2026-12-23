---
disable-model-invocation: true
---

# `/worklog` — ADD and USER-ADD

Read at an `add` or `user-add` invocation. Entry formats and call shorthands: `worklog_formats.md`.

## Operation: ADD

```bash
python3 .claude/tools/worklog.py add "<title>" --class <c> --scope <n> --domain "<Domain>" --context "<one line>" [--where <path>] [--source <ref>] [--when "after <condition>"|future] [--plan-doc "<Doc Title>"]
```

The tool refuses a duplicate, places the item, links a plan doc and patches the mirror. On a near-duplicate, surface the existing item; pass `--distinct` only when the user confirms it is a different one.

1. **Required fields.**
   - Title: short, imperative. One concern per item: a bundle splits into items here.
   - Class: `fix` / `debug` / `feature` / `refactor` / `test` / `docs` / `chore` / `design` (heuristics: `worklog_reference`).
   - Scope: 1–4 (scope table: `worklog_reference`).
   - Domain: from the canonical list; ask if ambiguous.
   - Context: one line on why this matters and what was observed, kept apart from what is inferred: an unmeasured cause is labeled a hypothesis, and a count or site list names the search that produced it, so the next reader can rerun it.

2. **Optional fields.**
   - `--where`: file path or scene reference where the work lands; anchor code by type and member, since line numbers drift.
   - `--source`: session name, PR ref, or commit hash that triggered the deferral. Evidence lives in a tracked home (a commit, plan or vault note): a scratch path does not survive.
   - `--when`: phrasing implying a prerequisite or phase gate ("once X is done", "after Y ships", "not until Z") → propose `after <condition>` or `future` and confirm. No timing signal → omit (ready by default). `future`, or Future Scope intent (`worklog_reference` §Future-scope triggers), parks the item outside the mirror.
   - `--plan-doc`: **required at scope 4.** The doc must exist in `TODO/`. No doc yet → prompt the user to create one, or downgrade to scope 3 if it fits inline.

3. **Inferred-values confirmation** (sparse `add` text): `Add to Worklog: <title> — <domain> · <class> · scope <n>?`. `y` accepts; overrides land inline (`y, scope 3` / `y, refactor not feature` / `y, domain spell`). A Future-Scope-bound proposal says "Future Scope" (`Add to Worklog Future Scope: …`), so the user knows the item is excluded from the mirror; `y, active not future` overrides it.

4. **Confirm:** `Added.` — or `Added to Future Scope.`

### Invocation contexts

An explicit `add` or `user-add` command asks only for missing fields (ADD: class, scope, domain, context; USER-ADD: domain, context). A triage proposal is confirmed once by its caller, so execute the recipe and honor inline overrides (`y, scope 3`, `y, domain spell`, `y, active not user-tasks`). The triage `to-user-tasks` caller skips USER-ADD's de-dup step, because the walker already exposed existing entries.

## Operation: USER-ADD

Append a `UTLINE` for items needing user judgment Claude cannot supply. Append-only — never modifies or deletes existing entries.

1. **De-dup search.** Active-operation carve-out to the never-read-passively rule: the result lands in the tool response and informs the confirm prompt.
   ```
   Grep(pattern="<title keywords>", path="DevProjects/{{PROJECT_NAME}}/Claude/TODO/User-Tasks.md")
   ```
   On near-match: `User-Tasks already has: <existing entry>. Add as distinct (y/n)?`. On `n`, abort.

2. **Compose the `UTLINE`.**
   - **Date:** today (when Claude flagged it, not the user's eventual action date).
   - **Title:** short, imperative and distinct from existing titles, no bold.
   - **Context:** one line that explains the owner's action.
   - **Domain:** from `worklog_reference` *Canonical domain list*.

3. **Inferred-values confirmation** (a route you propose): `Route to User-Tasks: <title> — <domain>?`. `y` accepts; `y, domain spell` overrides the domain; `y, active not user-tasks` cancels this add and reroutes to `/worklog add`.

4. **Append under the right `## <Domain>` heading,** at the **top** of the section, immediately after the heading line.

   **Domain section exists** — `SR(User-Tasks.md, search: "## <Domain Long-Form>\n", replace: "## <Domain Long-Form>\n<UTLINE>\n")`.
   **Domain section does NOT exist** — `APPEND(User-Tasks.md, "\n## <Domain Long-Form>\n<UTLINE>\n")`.

5. **`FM(User-Tasks.md)`** — NOT `Worklog.md`. **No mirror rewrite**: User-Tasks is excluded from the mirror by design.

6. **Confirm:** `Routed to User-Tasks.`

Invocation contexts: see ADD.
