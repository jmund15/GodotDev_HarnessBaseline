---
decision: it writes or edits a reference's declared delivery, or moves rule text into a reference and proves the move
reach:
  - path: .claude/reference/**/*.md
  - path: .claude/skills/*/reference/*.md
---
## Reach declarations

A reference declares the decision it serves and its precursors in frontmatter:

```yaml
---
decision: <one line>
reach:
  - companion: instruction_quality
  - artifact: rows
---
```

`decision:` is one line; the body's index line and the injected unit's head name it. A reference is reached when it declares a `reach:` key, a `preload:` consumer inlines it, or a hook reads its text and injects it. A hook or prose that only names the file's path is a pointer, so such a reference is unreached, a census fact. Each key kind is code that computes an observed fact, and which reference a key delivers is data:

| Kind | Fact it reads |
|---|---|
| `companion:<skill>` | the gated skill's load (a Skill call or a whole Read), and after a compaction the first call that finds a re-attached copy |
| `artifact:<field>` | a write of a dispatch artifact, parsed for its kind (a jobs or args file, a brief, a review spec) |
| `path:<glob>` | a Read of a file matching the glob |
| `read:<artifact>` | a Read of an artifact the harness writes (a fan-out output file, a Workflow result, the main check's report) |
| `event:<name>` | SessionStart(compact) while a task record is active |

Every kind injects the reference whole, once per context window, and none denies. A unit never exceeds `amend_delivery.HOOK_TEXT_CAP`, and the units one event delivers together fit one value, because a unit that does not fit drops whole.

Two frontmatter fields mark a class reference, one the edit gate maps a governed path to: `class: edit` joins the class map, and `sections: §<first>-§<last>` is the range of `SKILL.md` sections the reference holds, which the gate's deny and notices name. The class map reads only references declaring `class: edit`; when several of their `path:` globs match one path, the longest literal prefix wins, and a tie is unmapped. Any other reference declares neither field.

## Proving a split

No deny forces a load, so the proof is two records: the delivery record (`doc_in_context`, written by a whole Read or an in-cap injection, with the digest of the bytes delivered) and the observer row at each committing call, both within one context window. A committing call is a miss when a unit its keys declare has no delivery record for the current file. A split proves no rule lost its reader in five steps:
1. **Regression read** (§3b): list every decision the old body carries and name its home after the split. A decision with no home halts the split.
2. **Reach manifest:** one row per removed or moved line, in the commit body as a fenced `reach` block of JSON Lines beside `premises`, so a script checks it:

   ```json
   {"line": "<path> §<anchor>", "to": "<path or ->", "delivery": "body|companion:<skill>|<kind>:<value>|rail|tool|deleted:<§6 class>", "proof": "<test path>::<case>", "copy": "<channel delivering the other copy; deleted rows only>"}
   ```
3. **Fact checks**, deterministic, in the census and the proofs: no reference is unreached; every declared key has a planted proof (clean, planted, clean: §14) in which the precursor writes the record and a committing call after it logs `in_context`; every manifest destination exists and carries every key the manifest names for it; every unit is within `amend_delivery.HOOK_TEXT_CAP`, and the units due at one event fit one value; every re-attached body is under the cap.
4. **One judged step**, in the harness lens (`sa-harness-quality`): for each removed or moved line, does each declared precursor precede its decision in every window that faces it, and does the destination state the same decision in its own sentence (§5: shared vocabulary is not a home)? A pointer that keeps its trigger moment is a pointer; it passes only when a delivery above also holds the text.
5. **After landing**, the census reports per key the windows facing it, the committing calls delivered before effect, the misses, the late deliveries and the precursor windows with no commit. A miss is a defect traced to its cause: a missing key, a precursor that does not precede, or a Moment A decision whose rule unit is not in the body.
