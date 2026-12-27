---
name: gotcha_semantic_search_restricttodir_posix
description: "semantic-search restrictToDir: the proxy accepts any path spelling and the load hook ranks inside the folder. An empty narrowed result on an older install or a drifted plugin is not proof of absence; the stock engine also matches only repo-relative POSIX paths."
metadata: 
  node_type: memory
  type: reference
retire_when:
  - review-by: 2027-03-03
---

The stock engine behind `mcp__plugin_semantic-search_semantic-search__search` has two traps under `restrictToDir`:

1. It compares the value with stored repo-root-relative POSIX paths, so an absolute or backslash path matches nothing.
2. It ranks over the whole index and applies the filter after cutting at `limit`, so a folder that is outranked elsewhere answers `No results found` although it holds matches.

The proxy (`tools/semantic_search_idle_proxy.mjs`) removes the first by rewriting the path, and the load hook (`tools/semantic_search_csharp_hook.mjs`) removes the second. With both in place, `No results found` means that the path holds no indexed text.

**Why:** a narrowed empty result reads as "this folder is not indexed", which has nearly derailed a memory migration and left runs without the notes they searched for.

**How to apply:** before concluding that a folder lacks something, check which engine answered: an install older than the hook, or a result carrying the hook-off line, still has both traps. Confirm with an unrestricted query or Grep.

Related: [[project_memory_single_store_two_tier]].
