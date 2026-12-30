---
name: gotcha_merge_silently_drops_one_sided_add
description: "A merge can drop an addition from the incoming side with no conflict marker, and the result looks like a deliberate deletion; `git show --remerge-diff <merge>` tells them apart."
metadata: 
  node_type: memory
  type: project
retire_when:
  - review-by: 2027-12-30
---

A merge that reports success can still lose content the incoming side added, when whoever finished the
merge kept the wrong side of a file. There is no conflict marker and no warning.

**Why it hides:** a diff of two endpoints cannot tell "the merge dropped their addition" from "our branch
deleted it on purpose": both read as *our content differs from theirs*. Plain `git log -- <path>` names
no commit for the loss, because default history simplification skips the merge. The loss surfaces only
when a test that depended on the dropped content fails, and only if such a test exists.

**How to apply:** `git show --remerge-diff <merge>` redoes the merge and prints only what the recorded
result changed from it. A dropped addition shows as a removed line or file; a deletion our branch made
before the merge shows nothing. Sweep every merge on a branch at once:

```bash
git log --merges --remerge-diff --stat <base>..<branch>
```

Run it over the whole range, not over the one file a failing test pointed at: the same merge can have
dropped files no test covers. A merge that had conflicts also prints each conflict's resolution, so read
those hunks for a side that was dropped whole.

**Verified:** 2026-12-30, git 2.43, a scratch repository with one merge that dropped an added line and an
added file, and one that kept a deliberate deletion: the first printed both, the second printed nothing.
