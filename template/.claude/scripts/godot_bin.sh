#!/usr/bin/env bash
# Canonical engine invocation — statically allowlisted via `Bash(bash *)`, so auto mode
# approves it without classifier delegation.
# The raw `"$GODOT_BIN" ...` form prompts: expansions defeat static permission matching
# (simple_expansion -> cannot delegate to the auto-approval classifier -> manual prompt).
# Invocation: bash .claude/scripts/godot_bin.sh <engine args...> (e.g. --headless --path <dir> --script res://x.gd)
# Args pass through as discrete argv elements — no shell re-parse.
# Agent runs isolate APPDATA under LOCALAPPDATA/{{PROJECT_NAME}}/agent-appdata/<checkout>-<path hash>, by the checkout
# the engine opens, so runs on two checkouts never share a log or a save.
# A windowed run is muted and drawn on a hidden display (hidden_display.py), because its window and its sounds would land
# on whatever the owner is doing. An editor and a run on the owner's own data are for the owner, so they show and sound.
# ENGINE_OWNER_USERDATA=1 explicitly opts into inherited owner data. USERDIR on stderr
# names the actual user:// folder (including Godot/app_userdata/{{PROJECT_NAME}}), once per run.
# It imports nothing, because it holds no checkout lock: it refuses a project changed since its last import
# (engine_import.py --check) and names engine_run.ps1, which imports first. engine_run.ps1 passes --harness-imported
# as the first argument, stripped here, when it has just imported: an argument reaches this process and nothing later.
set -euo pipefail
IMPORTED=""
if [ "${1:-}" = "--harness-imported" ]; then IMPORTED=1; shift; fi
ENGINE="${GODOT_BIN:-}"
if [ -z "$ENGINE" ] || [ ! -f "$ENGINE" ]; then
  echo "godot_bin.sh: GODOT_BIN is unset or missing ('${ENGINE}')" >&2
  exit 1
fi
SCRIPT_DIR="$(dirname "${BASH_SOURCE[0]}")"
# cygpath is needed when a native Python receives a Git Bash /c/... script path.
if command -v cygpath >/dev/null 2>&1; then
  SCRIPT_DIR="$(cygpath -am "$SCRIPT_DIR")"
fi
# The project the engine opens: --path, else the caller's folder when it holds one, else this script's checkout.
PROJECT="$SCRIPT_DIR/../.."
[ ! -f project.godot ] || PROJECT="."
PREV=""
# An editor start, an import and a solution build import by themselves; a version or help query opens no project.
OWN_IMPORT=""
WINDOWLESS=""
SOUND=""
ENGINE_ARGS=0
for ARG in "$@"; do
  if [ "$ARG" = "--" ]; then break; fi
  ENGINE_ARGS=$((ENGINE_ARGS + 1))
  if [ "$PREV" = "--path" ]; then PROJECT="$ARG"; fi
  case "$ARG" in
    --path=*) PROJECT="${ARG#--path=}" ;;
    --import|--editor|-e|--build-solutions|--version|--help) OWN_IMPORT=1 ;;
    --headless) WINDOWLESS=1 ;;
    --audio-driver) SOUND=1 ;;
  esac
  PREV="$ARG"
done
ISOLATION="$(python3 "$SCRIPT_DIR/engine_userdata.py" --repo "$PROJECT" --engine "$ENGINE" --shell)"
eval "$ISOLATION"
printf 'USERDIR=%s\n' "$USERDIR" >&2
if [ -z "$IMPORTED$OWN_IMPORT" ] && [ -f "$PROJECT/project.godot" ]; then
  if ! python3 "$SCRIPT_DIR/engine_import.py" "$PROJECT" --check >&2; then
    echo "godot_bin.sh: not launched: $PROJECT is not imported as it stands, and this launcher does not import. Run the same arguments through: pwsh -NoProfile -File $SCRIPT_DIR/engine_run.ps1 <args>" >&2
    exit 1
  fi
fi
if [ -n "$WINDOWLESS$OWN_IMPORT" ] || [ "${ENGINE_OWNER_USERDATA:-}" = "1" ]; then exec "$ENGINE" "$@"; fi
echo 'DISPLAY=hidden and muted; ENGINE_OWNER_USERDATA=1 opens it on screen, with sound, for the owner' >&2
# The engine reads its own arguments up to `--`.
if [ -z "$SOUND" ]; then set -- "${@:1:ENGINE_ARGS}" --audio-driver Dummy "${@:ENGINE_ARGS+1}"; fi
# Only a Windows shell has a hidden display, and it starts only a real program: a script set as the engine runs as given.
case "$OSTYPE:$ENGINE" in
  msys*:*.[eE][xX][eE]|cygwin*:*.[eE][xX][eE]) exec python3 "$SCRIPT_DIR/hidden_display.py" "$(cygpath -w "$ENGINE")" "$@" ;;
esac
exec "$ENGINE" "$@"
