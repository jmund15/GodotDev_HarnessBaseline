#!/usr/bin/env bash
# fetch_source.sh resolver: a Godot docs URL resolves from the version-pinned cache — /en/stable/ is a
# moving alias, so the rendered page cannot be pinned to the engine, and the cache holds the source that
# page is generated from. A CLASS page never reaches the network. A guide the cache cannot answer DOES
# fetch: the host is only intermittently Cloudflare-gated, so refusing it outright throws away a source
# that usually works.
#
# Contract (fetch_source.sh header): exit 2 = not this resolver's URL; otherwise one manifest row,
# exit 0 = OK, exit 1 = refused.
set -uo pipefail

url="$1"
[[ "$url" == *docs.godotengine.org* ]] || exit 2

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
CACHE="$REPO_ROOT/.claude/cache/godot-docs"
winpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi; }
answer() { printf 'OK\tcache\t%s\t%s\t%s\n' "$(wc -c < "$1" | tr -d ' ')" "$(winpath "$1")" "$url"; exit 0; }

cls=""
[[ "$url" =~ class_([a-z0-9_]+)\.html ]] && cls="${BASH_REMATCH[1]}"
if [[ -z "$cls" ]]; then
  if [[ "$url" =~ /en/([^/]+)/([^?#]+)\.html ]]; then
    release="${BASH_REMATCH[1]}"; page="$CACHE/guides/${BASH_REMATCH[2]}.rst"
    pinned="$(cut -d. -f1,2 "$CACHE/.stamp" 2>/dev/null)"
    # A URL that names another release asks about that release, so the pinned page would answer it wrongly.
    if [[ -f "$page" ]] && [[ "$release" == "$pinned" || ! "$release" =~ ^[0-9] ]]; then answer "$page"; fi
  fi
  echo "fetch_source: note — docs.godotengine.org is intermittently Cloudflare-gated; on a" >&2
  echo "  CHALLENGE or non-2xx below, search the pinned guides in .claude/cache/godot-docs/guides/" >&2
  echo "  (build: .claude/scripts/godot_docs_cache.sh)." >&2
  exit 2
fi

hit=""
[[ -d "$CACHE/doc/classes" ]] && hit="$(find "$CACHE/doc/classes" -iname "${cls}.xml" | head -1)"
[[ -n "$hit" ]] && answer "$hit"
printf 'BLOCKED\t-\t0\t-\t%s\n' "$url"
echo "fetch_source: class '$cls' is not in the version-pinned cache, and the rendered page" >&2
echo "  cannot be pinned to the engine. Build the cache: .claude/scripts/godot_docs_cache.sh" >&2
exit 1
