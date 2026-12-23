#!/usr/bin/env python3
"""Liveness, version, model-list and attestation reads of raine/claude-code-proxy, for tools/job_proxy.py.

Subcommands (claude_profile_functions.ps1 and the runner's background prune):
  continuation <proxy_exe> print 1 iff that build is safe for WebSocket continuation, else 0
  server-compaction <proxy_exe>
                           print 1 iff that build supports tested native compaction, else 0
  prune <days>             delete the capture folders of sessions idle for <days> (prune_traffic)
"""

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / ".claude" / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks"))
import glob
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cli_envelope  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "hooks"))
import _file_lock  # noqa: E402

# `/healthz`, not `/health` -- measured 2026-08-20 against v0.1.35, where `/health` returns
# 404. A launcher polling the wrong path never sees ready and times out on a proxy that came
# up fine, which reads as "the proxy is broken" rather than "the path is wrong".
HEALTH_PATH = "/healthz"

# The proxy writes captures under the XDG state dir even on Windows, where it renders as a
# mixed separator (`C:\Users\x/.local/state/...`) -- glob handles both, os.path.join would not.
TRAFFIC_ROOT = os.path.expanduser("~/.local/state/claude-code-proxy/traffic")

# Without previous_response_id the proxy opens a fresh WebSocket every turn -- the handshake churn
# behind intermittent upstream 403s (raine/claude-code-proxy#87). Builds before 0.1.36 carry the
# continuation bugs that make turning it on unsafe, and the proxy re-reads the setting per request,
# so launchers pass it explicitly both ways. Unknown version reads as unsupported.
CONTINUATION_MIN_VERSION = (0, 1, 36)
SERVER_COMPACTION_MIN_VERSION = (0, 1, 39)
COMPACT_MESSAGE_PREFIX = "CRITICAL: Respond with TEXT ONLY. Do NOT call any tools."
COMPACT_MESSAGE_TASK = "Your task is to create a detailed summary of the conversation so far"


def version_at_least(version_text, minimum):
    m = re.fullmatch(r"\s*claude-code-proxy\s+v?(\d+)\.(\d+)\.(\d+)\s*", version_text or "")
    return bool(m) and tuple(int(x) for x in m.groups()) >= minimum


def continuation_supported(version_text):
    return version_at_least(version_text, CONTINUATION_MIN_VERSION)


def server_compaction_supported(version_text):
    return version_at_least(version_text, SERVER_COMPACTION_MIN_VERSION)


def proxy_version_text(exe):
    try:
        result = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def proxy_models_text(exe):
    try:
        result = subprocess.run([exe, "models"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def serves(models_text, model_id):
    """A build's model list is its compiled list plus, in catalog-reading builds, every model
    ~/.codex/models_cache.json lists; an unlisted id dies upstream on `400 Unknown model`."""
    return model_id in re.split(r"[\s,;:]+", models_text or "")


def user_scope_ccp_bin():
    """CCP_BIN as the owner last set it. A long-lived session keeps the value it inherited at launch."""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return winreg.QueryValueEx(key, "CCP_BIN")[0] or None
    except OSError:
        return None


def resolve_bin(scope_process=False):
    """The proxy executable, in the launcher's lookup order: the owner's user-scope CCP_BIN (unless
    the caller pinned this process's), then CCP_BIN, the installed path, PATH. None when absent."""
    if not scope_process:
        scoped = user_scope_ccp_bin()
        if scoped:
            return scoped
    if os.environ.get("CCP_BIN"):
        return os.environ["CCP_BIN"]
    installed = os.path.expanduser("~/AppData/Local/claude-code-proxy/claude-code-proxy.exe")
    if os.access(installed, os.X_OK):
        return installed
    return shutil.which("claude-code-proxy")


def serves_check(exe, model_id):
    """-> (rc, reason): 0 served, 1 not served, 3 unverifiable."""
    text = proxy_models_text(exe)
    if not text.strip():
        return 3, f"cannot read the model list of {exe}: `{exe} models` failed or printed nothing"
    if serves(text, model_id):
        return 0, ""
    reason = f"proxy {exe} does not serve {model_id}; every dispatch would fail with 400 Unknown model."
    scoped = user_scope_ccp_bin()
    if scoped and os.path.normcase(os.path.normpath(scoped)) != os.path.normcase(os.path.normpath(exe)):
        reason += f" The user-scope CCP_BIN is {scoped}; this process inherited an older value, so relaunch with CCP_BIN={scoped}."
    else:
        reason += (" Run `codex` once so ~/.codex/models_cache.json lists it (a catalog-reading build serves every model"
                   " listed there); if the catalog already lists it, set CCP_BIN to a catalog-reading build.")
    return 1, reason


def healthy(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{HEALTH_PATH}", timeout=2) as r:
            return json.loads(r.read(256).decode("utf-8", "replace")).get("ok") is True
    except Exception:
        return False


def freeport():
    """Ask the OS for a port, then release it.

    Inherently racy -- another process can claim it in the gap -- but the alternative is a
    fixed port, and a fixed port cannot be per-dispatch: the proxy reads its model and effort
    pins from its OWN environment at startup, so two dispatches wanting different pins need
    two proxies. A lost race surfaces immediately as a bind failure in the proxy log, which is
    a better failure than two dispatches silently sharing one pin.
    """
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _session_id(value):
    try:
        return str(uuid.UUID(value)) if isinstance(value, str) else None
    except ValueError:
        return None


def session_from_output(raw):
    """Read CLI envelope identity, never session-like text inside a model's answer."""
    return cli_envelope.session_id(cli_envelope.events(raw))


def _is_compaction_request(body):
    if not isinstance(body, dict):
        return False
    for item in body.get("input") or []:
        if isinstance(item, dict) and item.get("type") == "compaction_trigger":
            return True  # the adapter's native server compaction (its developer text is not the client's)
        if not (isinstance(item, dict)
                and item.get("type") == "message"
                and item.get("role") == "developer"):
            continue
        content = item.get("content")
        if isinstance(content, str):
            texts = [content]
        elif isinstance(content, list):
            texts = [part.get("text") for part in content
                     if isinstance(part, dict) and part.get("type") == "input_text"]
        else:
            texts = []
        if any(isinstance(text, str)
               and text.startswith(COMPACT_MESSAGE_PREFIX)
               and COMPACT_MESSAGE_TASK in text
               for text in texts):
            return True
    return False


def _prune_lock_path():
    return os.path.join(os.path.dirname(os.path.normpath(TRAFFIC_ROOT)), "traffic-prune.lock")


def prune_traffic(days):
    """Delete each session's capture folder no request has reached for `days`, and return how many went.
    Captures hold prompts, and `attest` reads only those written since its own launch, so an idle session's
    folder has no reader. A session folder's time moves when a request adds its folder. One prune runs at a
    time: a large store takes hours, and a prune that finds another running returns 0."""
    cutoff = time.time() - days * 86400
    try:
        entries = list(os.scandir(TRAFFIC_ROOT))
    except OSError:
        return 0
    held = _file_lock.acquire(_prune_lock_path(), 0)
    if held is None:
        return 0
    removed = 0
    try:
        for entry in entries:
            try:
                idle = entry.is_dir(follow_symlinks=False) and entry.stat(follow_symlinks=False).st_mtime < cutoff
            except OSError:
                continue
            if idle:
                shutil.rmtree(entry.path, ignore_errors=True)
                removed += not os.path.exists(entry.path)
    finally:
        _file_lock.release(held)
    return removed


def attest(since, session_id=None):
    """Session-scoped proxy request metadata; this does not prove generation acceptance."""
    sid = _session_id(session_id)
    if not sid:
        return None
    candidates = []
    pattern = os.path.join(TRAFFIC_ROOT, sid, "*", "*-upstream-request.json")
    for path in glob.iglob(pattern):
        try:
            mt = os.path.getmtime(path)
        except OSError:
            continue
        if mt >= since:
            candidates.append((mt, path))
    for _, path in sorted(candidates, reverse=True):
        try:
            with open(path, encoding="utf-8") as fh:
                body = json.load(fh)
            if _is_compaction_request(body):
                continue
            model = body.get("model")
            reasoning = body.get("reasoning") or {}
            if not isinstance(model, str) or not model:
                continue
            effort = reasoning.get("effort") if isinstance(reasoning, dict) else None
            return model, effort
        except (OSError, ValueError, AttributeError):
            continue
    return None


def main(argv):
    if len(argv) < 2:
        print(usage(__doc__), file=sys.stderr)
        return 2
    cmd = argv[1]
    if cmd == "continuation":
        if len(argv) < 3:
            return 2
        print(1 if continuation_supported(proxy_version_text(argv[2])) else 0)
        return 0
    if cmd == "server-compaction":
        if len(argv) < 3:
            return 2
        print(1 if server_compaction_supported(proxy_version_text(argv[2])) else 0)
        return 0
    if cmd == "prune":
        try:
            days = float(argv[2])
        except (IndexError, ValueError):
            return 2
        if not math.isfinite(days) or days < 0:
            return 2
        prune_traffic(days)
        return 0
    print(f"unknown subcommand: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
