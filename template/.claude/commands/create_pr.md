---
allowed-tools: Bash(gh pr create:*), Bash(gh pr list:*), Bash(gh pr edit:*), Bash(gh pr view:*), Bash(gh label:*), Bash(git log:*), Bash(git diff:*), Bash(git status:*), Bash(git branch:*), Bash(git rev-parse:*), Bash(rm:*), Glob, Grep, Read, Write, Skill
description: Create or update the branch's PR with enforced conventions - labels, body template, fidelity rules
---

Create a {{PROJECT_NAME}} PR (or update the branch's existing one) with enforced conventions: labels, body template, and fidelity-preserving updates.

**Prerequisite:** the work is committed. Step 1 pushes the branch when origin lacks its commits.

Read the paired repos from `adaptation.json` `paired_repos` and each one's rule file from `paired_repo_rules`. A paired repo's PR must merge first, and its rule file leads to the pairing procedure: detect the pointer change after Step 1, create or find the paired PR before Step 3-Create, update it after Step 3, and cross-reference both bodies.

## Arguments
- `$ARGUMENTS` — Optional PR title override. If omitted, derives from commit history.

---

## Step 1: Gather Context

```bash
git branch --show-current
git status
git log main..HEAD --oneline
git diff main..HEAD --stat
```

Verify:
- Not on `main` — abort if so
- Branch is pushed to origin: with unpushed commits, run `git push origin <branch>`, never `/commit_push`, which can land the branch on the default branch instead
- There are commits ahead of `main`

Extract the worktree name from the branch: `claude/<worktree-name>` → `<worktree-name>`.

**Mode detection:**
```bash
gh pr list --head <current-branch> --state open --json number,title,body
```
- No PR for this branch → **CREATE mode** (Step 3-Create).
- PR exists → **UPDATE mode** (Step 3-Update). Cache `body` for fidelity-preserving merge.

---

## Step 2: Classify & Label

If the project ships a PR classification procedure (the coding layer supplies one among the command agents), classify and label per that procedure (Domain, Type, Label Colors, and `gh label` commands). Otherwise classify by conventional-commit type alone (`feat`/`fix`/`refactor`/`chore`/`docs`) and apply matching labels if the repo defines them. Use `git diff main..HEAD --name-only` to determine changed files.

A change a person must judge carries the project's play list (from its test-checklist command, where it has one) as a `Play list:` line in the body's Test plan, and each new player-visible surface names how to reach it.

---

## Step 3-Create: Create {{PROJECT_NAME}} PR (CREATE mode only)

### Title
Use `$ARGUMENTS` if provided. Otherwise, derive from commit history:
- Single-concern branch → use the primary commit's message
- Multi-concern branch → summarize with conventional commit format: `<type>(<scope>): <description>`
- The title is one conventional-commit line naming the change; detail goes in the body

### Body Template

**Body-file pattern (all PR bodies in this command):** `Write` the body to a temp file (session scratchpad), pass `--body-file`, `rm` the temp after, because inline quoting mangles a long body.

`Write` this body to a temp file, then `gh pr create --title "<title>" --body-file "<temp-file>"`:

```markdown
## Summary
- <bullet 1: primary change>
- <bullet 2: secondary change, if any>
- <bullet 3: etc.>

## Key design decisions
- <decision 1 with rationale>
- <decision 2 with rationale>

## Verification
- <optional: one line on how the change was verified, if non-obvious>

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

**Template rules:**
- **Key design decisions:** Only include if there are notable architectural choices. Omit for simple fixes.
- **Verification:** One optional notes line; omit when the Summary already makes it obvious. (Where the pairing procedure above holds a test-plan template, that template replaces this section in every PR, with or without a paired change.)

### Apply Labels (Step 2)

After PR creation, apply the labels determined in Step 2.

---

## Step 3-Update: Update existing {{PROJECT_NAME}} PR (UPDATE mode only)

Append a `## Review-pass updates` (or `## Follow-up commits`) section to the cached body. Two hard rules:

**Rule 1 — Preserve original body fidelity.** Summary + Key design decisions from the cached body stay verbatim, EXCEPT for surgical fixes to claims invalidated by new commits (e.g., a removed field that the original body described as load-bearing). Call out each surgical fix in the new section so the diff is visible. Never rewrite the original PR's prose — that's revisionism that obscures original intent and erases reviewer history.

**Rule 2 — Update length must be proportional to commits added.** Update sections are NOT mini-PR-bodies. Detail belongs in commit messages; the PR body needs only the WHAT changed at a high level. An update section tells a reviewer what the new commits change, in proportion to them, and never outgrows the original summary. New commits that form a separate concern stay on this PR under their own update heading (`CLAUDE.core.md` *Commits*).

Cite the commit range once at the section top; let reviewers click through for per-commit detail rather than restating it in the body.

Title: leave unchanged unless the update fundamentally repositions the PR's intent.

`Write` this body to a temp file, then `gh pr edit <pr-number> --body-file "<temp-file>"` (body-file pattern — Step 3-Create):

```markdown
<verbatim original Summary>
<verbatim original Key design decisions, with surgical fixes if any>

## Review-pass updates (<N> commits post-original)
<one short paragraph: scope + commit range>

- **<theme>**: <one-line highlight>
- **<theme>**: <one-line highlight>
- **Deferred**: <worklog candidates>

See commit messages for per-finding rationale.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
```

Labels: re-check whether the new commits introduce a domain or type not yet labeled (e.g., review-pass added `tests` where original was pure `feature` → add `tests` label). Don't churn existing labels.

---

## Step 4: Summary

Print a summary:

```
╔════════════════════════════════════════════════╗
║  PR Created / Updated                           ║
╠════════════════════════════════════════════════╣
║  #<N> — <title>                                 ║
║  Labels: <label1>, <label2>                     ║
╚════════════════════════════════════════════════╝
```

---

## Constraints

- **Read-only for code** — this command never modifies source files
- **Never commit** — report uncommitted work and leave it; the only pushes are Step 1's push of the branch and the pairing procedure's push of a missing paired branch
- **No confirmation prompt** — the request for a PR authorizes `gh pr create` / `gh pr edit`, and choosing to run this command yourself is no such request (`CLAUDE.interactive.md` §Landing what you finish); show the applied title and body in the Step 4 summary
- **Labels at creation time** — don't defer them to merge time
