# Doc production — spot-check, offline policy, review gate (§2–§4)

## §2. Rationale spot-check

After `write_doc` returns the structure digest, read load-bearing sections and cited artifacts in bounded calls until their claims, preserved blocks and links can be checked. A single read is sufficient only when it covers them.

- [ ] Each rejected approach names a SPECIFIC reason for rejection (not "less suitable" / "didn't fit").
- [ ] Each architectural commitment cites a concrete invariant, file path, or class name.
- [ ] No conversational provenance markers ("user surfaced", "per user direction") appear inline — those belong in the commit or the session.
- [ ] Idea pools state the target count and hold the complete pool.

If any check fails on a worker-written doc, refine the spec with explicit Must-include facts addressing the gap and re-run `write_doc`; do not edit that doc directly, so the worker stays the single author for voice consistency. A directly authored doc (§3, or the design doc per `flow_and_frontier.md` §8 Consumption) is corrected by editing it.

**Why this step exists:** pure structure-digest verification cannot detect rationale-density drift — compressed worker output passes structural checks while losing rejected-approach rationale.

---

## §3. write_doc Offline Policy

Brainstorm-doc reads (`Read`) and saves (`Write`/`Edit`) hit the vault filesystem directly. Full convention: the `obsidian_conventions` skill.

**`write_doc` offline:** the substitute executor follows `CLAUDE.core.md` §9 *Search/fetch and every shell read* and `orchestration` §5. Author directly with a native `Write` from the calling skill's template; the §2 rationale checks still apply. Provenance and per-machine availability: `environment_bootstrap`.

---

## §4. User review gate

After the calling skill's spec-review loop passes, tell the user where the doc is and what changed, then act on what they have already ruled on:

- **Everything the doc decides was settled with them before it was written:** go on to the calling skill's next step, because a second approval of the same content costs them a read and decides nothing.
- **The doc holds a decision they have not ruled on** (the review loop added or changed one, or the doc is where they first meet it): name each one, ask for approval of those, and go on once they approve.

> "Spec saved to `<path>`. Changed: <what>. Next step: <continue / hand off to the next skill>. Needs your approval: <each new decision, or nothing>."

If they request changes, make them and re-run the spec review loop.
