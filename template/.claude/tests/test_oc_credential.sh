#!/usr/bin/env bash
# opencode_sidecar.sh oc_credential: SC_UPSTREAM_KEY, when set, is the upstream credential, so a launcher for a local
# server (local_llama_sidecar.sh) keeps the env file's OPENCODE_API_KEY off the wire. Unset, the env file's key serves.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
R="$HERE/.."
D="$(mktemp -d)"
trap 'rm -rf "$D"' EXIT
fail=0
. "$R/scripts/lib/sidecar_common.sh"
eval "$(sed -n '/^oc_read_key() {/,/^}/p;/^oc_credential() {/,/^}/p' "$R/scripts/opencode_sidecar.sh")"
ENV_FILE="$D/env.cmd"
printf 'set OPENCODE_API_KEY=sk-fake-zen\r\n' > "$ENV_FILE"

unset SC_UPSTREAM_KEY; oc_credential got
[ "$got" = "sk-fake-zen" ] || { echo "FAIL: unset override must read the env file key, got '$got'"; fail=1; }
SC_UPSTREAM_KEY=local oc_credential got
[ "$got" = "local" ] || { echo "FAIL: SC_UPSTREAM_KEY=local must be the credential, got '$got'"; fail=1; }
SC_UPSTREAM_KEY= oc_credential got
[ "$got" = "sk-fake-zen" ] || { echo "FAIL: an empty override must not count as set, got '$got'"; fail=1; }

[ "$fail" = 0 ] && echo "PASS: oc_credential honours SC_UPSTREAM_KEY"
exit "$fail"
