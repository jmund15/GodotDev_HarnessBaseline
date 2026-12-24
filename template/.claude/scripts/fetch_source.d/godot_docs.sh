#!/usr/bin/env bash
# fetch_source.sh resolver: a Godot docs URL resolves from the version-pinned cache — /en/stable/ is a
# moving alias, so the rendered page cannot be pinned to the engine, and the cache holds the source that
# page is generated from. A CLASS page of `stable` or of the cache's release never reaches the network. Two
# pages DO fetch: a guide the cache cannot answer, because the host is only intermittently Cloudflare-gated and
# usually works, and any page of another release, because its URL asks about that release and the pinned page
# would answer it wrongly.
#
# Contract (fetch_source.sh header): exit 2 = not this resolver's URL; otherwise one manifest row,
# exit 0 = OK, exit 1 = refused.
set -uo pipefail

url="$1"
[[ "$url" == *docs.godotengine.org* ]] || exit 2

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
CACHE="$REPO_ROOT/.claude/cache/godot-docs"
if [[ ! -d "$CACHE" ]]; then  # gitignored, so a linked worktree reads the main checkout's until it builds its own
  common="$(git -C "$REPO_ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)"
  main="${common%/.git}/$(git -C "$REPO_ROOT" rev-parse --show-prefix 2>/dev/null)"  # keeps a nested root's depth
  [[ -d "$main.claude/cache/godot-docs" ]] && CACHE="$main.claude/cache/godot-docs"
fi
pinned="$(cut -d. -f1,2 "$CACHE/.stamp" 2>/dev/null)"
winpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi; }
answer() { printf 'OK\tcache\t%s\t%s\t%s\n' "$(wc -c < "$1" | tr -d ' ')" "$(winpath "$1")" "$url"; exit 0; }

release="" page=""
[[ "$url" =~ /en/([^/]+)/([^?#]+)\.html ]] && { release="${BASH_REMATCH[1]}"; page="${BASH_REMATCH[2]}"; }
if [[ "$release" == stable || ( -n "$pinned" && "$release" == "$pinned" ) ]]; then
  if [[ "$page" =~ ^classes/class_((@|%40)?[a-z0-9_]+)$ ]]; then
    cls="${BASH_REMATCH[1]/\%40/@}"; hit=""
    [[ -d "$CACHE/doc/classes" ]] && hit="$(find "$CACHE/doc/classes" -iname "${cls}.xml" | head -1)"
    [[ -n "$hit" ]] && answer "$hit"
    printf 'BLOCKED\t-\t0\t-\t%s\n' "$url"
    echo "fetch_source: class '$cls' is not in the version-pinned cache, and the rendered page" >&2
    echo "  cannot be pinned to the engine. Build the cache: .claude/scripts/godot_docs_cache.sh" >&2
    exit 1
  fi
  [[ -f "$CACHE/guides/$page.rst" ]] && answer "$CACHE/guides/$page.rst"
fi
echo "fetch_source: note — docs.godotengine.org is intermittently Cloudflare-gated, so a CHALLENGE or non-2xx" >&2
echo "  below says nothing about the page. The pinned docs are release ${pinned:-(no cache)}, in .claude/cache/godot-docs/" >&2
echo "  (build: .claude/scripts/godot_docs_cache.sh)." >&2
exit 2
