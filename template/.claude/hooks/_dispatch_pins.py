"""Pins a Workflow call declares: the jobs its args enumerate and the script text it runs.

Shared by hooks/workflow_provider_guard.py (policy) and hooks/dispatch_table.py (display). Imports no
quota or band code. Proof: tests/test_dispatch_pins.py.
"""
import json
import os
import re
import sys


def _registry_modules():
    """(model_registry, _session_transport), or (None, None) when either cannot import."""
    try:
        import _session_transport  # puts tools/ on sys.path
        import model_registry
        return model_registry, _session_transport
    except Exception:
        return None, None


# ---------------------------------------------------------------- a transport's tier pins

def native_pin(row, transport):
    """The name a native Workflow call uses for `row`: on the host transport, the alias when
    it is the family name (the only kind its runtime resolves), else the id; the canonical id on a
    proxied endpoint. A versioned alias (`opus5`) or a new version the client does not yet serve
    for the family name reaches the runtime only by id."""
    _mr, st = _registry_modules()
    host = st.HOST_TRANSPORT if st else None
    if transport != host:
        return row.get("id")
    alias, family = row.get("alias"), row.get("family")
    if family and alias != family:
        return row.get("id")
    return alias or row.get("id")


def native_legal_pins(transport, data):
    """Every name a native call on the host `transport` may pin: each dispatchable row's id and its
    `native_pin`. A versioned alias is left out, because the runtime would receive it unresolved."""
    _mr, st = _registry_modules()
    if st is None:
        return set()
    out = set()
    for row in st._dispatchable_rows(transport, data, transport):
        out |= {row.get("id"), native_pin(row, transport)}
    return {name for name in out if name}


def tier_rows(tier, transport, data):
    """Registry rows on `transport` that `transport` may dispatch to and that serve `tier`."""
    mr, _st = _registry_modules()
    return [m for m in mr.rows_for_tier(tier, data, seat=transport)
            if m.get("transport") == transport]


def _call_args(tool_input):
    a = tool_input.get("args")
    if isinstance(a, str):
        try:
            a = json.loads(a)
        except Exception:
            return {}
    return a if isinstance(a, dict) else {}


# `args.jobsFile`: a Workflow call that carries a path instead of its jobs. A script cannot read files,
# so the PreToolUse chain expands the path (hooks/pre_workflow_dispatch.py) and every reader of a call's
# args sees the same expansion through `_args`.
JOBS_FILE_ROOT = ".claude/scratch/"


def _jobs_file_load(args, root=None):
    """(expanded args, None) or (None, refusal reason) for a call's args that name a `jobsFile`, read under `root`'s
    `.claude/scratch/` (the session's checkout; the project dir when not given)."""
    path = args.get("jobsFile")
    if not isinstance(path, str) or not path.strip():
        return None, "args.jobsFile must be a non-empty path string."
    if "jobs" in args:
        return None, ("args.jobsFile sits beside args.jobs: a call carries its jobs in the file or inline, never "
                      "both. Send only {jobsFile}.")
    root = os.path.realpath(root or _project_dir())
    full = os.path.realpath(path if os.path.isabs(path) else os.path.join(root, path))
    scratch = os.path.normcase(os.path.join(root, *JOBS_FILE_ROOT.strip("/").split("/"))) + os.sep
    if not os.path.normcase(full).startswith(scratch):
        return None, "args.jobsFile %r is outside %s of this checkout; the fan-out writes it there." % (path, JOBS_FILE_ROOT)
    try:
        with open(full, encoding="utf-8") as fh:
            loaded = json.load(fh)
    except (OSError, ValueError) as exc:
        return None, "args.jobsFile %r could not be read as JSON (%s: %s)." % (path, type(exc).__name__, exc)
    if not isinstance(loaded, dict):
        return None, "args.jobsFile %r must hold a JSON object of Workflow args." % path
    for holder in [loaded] + [u for u in loaded.get("jobs") or [] if isinstance(u, dict)]:
        for key in holder:
            if key.startswith("__"):
                return None, ("args.jobsFile %r holds %r. Injected keys stay inline "
                              "(workflow_provider_guard)." % (path, key))
    expanded = {k: v for k, v in args.items() if k != "jobsFile"}
    # `__jobsFile` keeps the path the jobs came from, so a launch reader after the expansion still names the file
    return {**loaded, **expanded, "__jobsFile": path}, None


def jobs_file_refusal(tool_input, root=None):
    """The reason a call's `args.jobsFile` cannot be expanded, or None (no jobsFile, or it expands)."""
    args = _call_args(tool_input)
    if "jobsFile" not in args:
        return None
    return _jobs_file_load(args, root)[1]


def expanded_args(tool_input, root=None):
    """The call's `args` dict with `jobsFile` expanded, or None when there is no jobsFile or it is refused."""
    args = _call_args(tool_input)
    if "jobsFile" not in args:
        return None
    return _jobs_file_load(args, root)[0]


def _args(tool_input, root=None):
    a = _call_args(tool_input)
    if "jobsFile" in a:
        return _jobs_file_load(a, root)[0] or a
    return a


def _project_dir(payload=None):
    """The checkout the call runs in (`_checkout_root.call_root`), so a relative `jobsFile`/`scriptPath` is
    read where the call resolves it; the environment's checkout only with no usable payload cwd."""
    import _checkout_root
    return _checkout_root.call_root_or_env(payload) or os.path.dirname(os.path.dirname(os.path.dirname(__file__)))


# A native job names its tool inventory by `kind` alone (`guards/tool_profiles.json`); each retired key
# names its replacement, and the engines and the hook refuse a job that still carries one.
RETIRED_JOB_KEYS = {
    "agentType": "the `kind` row sets the agent type",
    "shape": "use `kind` (guards/tool_profiles.json `kinds`)",
    "readOnly": "a reviewer, scout, judge or gate job cannot write and an author job can: pick the kind",
}


def dispatch_jobs(payload):
    """[{label, model, effort, kind, ...}] per job this call's ARGS declare, with the caller's literal
    `model`/`effort` (None when omitted). No engine fills an omitted pin: each refuses the call. `retired`
    lists the job keys a kind replaced (`RETIRED_JOB_KEYS`) that the entry still carries. `runs` and `writes` ride
    as written, and only when the entry carries them (`tool_profiles.declared_operations`)."""
    a = _args(payload.get("tool_input") or {}, _project_dir(payload))
    out = []

    def job(j, label_key, default_label):
        return {"label": str(j.get(label_key) or default_label), "model": j.get("model") or None,
                "effort": j.get("effort") or None, "agentType": j.get("agentType") or None,
                "kind": j.get("kind") or None, "retired": [k for k in RETIRED_JOB_KEYS if k in j],
                "railTier": j.get("railTier") or None,
                "tools": j.get("tools") or None, "promptPath": j.get("promptPath") or None,
                "prompt": j.get("prompt") or None, "contextFiles": j.get("contextFiles") or None,
                "schema": j.get("schema") or None, "schemaFile": j.get("schemaFile") or None,
                **{key: j[key] for key in ("runs", "writes") if key in j}}

    for j in a.get("jobs") or []:
        out.append(job(j or {}, "label", "job"))
    for lens in a.get("lenses") or []:
        out.append(job(lens or {}, "key", "lens"))
    return out


# Characters of a `scriptPath` file this hook will read. The committed workflows are all well under
# it; the cap exists so a caller-supplied path cannot set this hook's cost.
SCRIPT_READ_CAP = 512 * 1024

_COMMENT_RE = re.compile(r"/\*.*?\*/|(?<![:'\"`\\])//[^\n]*", re.S)


def _strip_comments(text):
    """Blank out JS comments before scanning for pins.

    Load-bearing, not tidiness: these scripts DOCUMENT their pin conventions in comments
    (`dispatch.js` explains its pin vocabulary in prose directly above the code), so a
    scanner that reads comments denies a script whose executable pins are all legal. A guard that
    misfires on its own doctrine spends the credibility that makes true positives land
    (`rules/harness_tooling.md`). The `//` arm refuses to match after `:` or a quote so a URL
    (`https://…`) is not read as a comment.
    """
    return _COMMENT_RE.sub(lambda m: " " * len(m.group(0)), text)


def script_blobs(payload):
    """([(label, comment-stripped text)], [incomplete reasons]) for a Workflow's inline script and
    the file its `scriptPath` names."""
    ti = payload.get("tool_input") or {}
    if payload.get("tool_name") != "Workflow":
        return [], []
    incomplete = []
    blobs = []
    inline = ti.get("script")
    if isinstance(inline, str) and inline:
        blobs.append(("inline-script", inline))
    path = str(ti.get("scriptPath") or "")
    if path:
        try:
            root = _project_dir(payload)
            full = path if os.path.isabs(path) else os.path.join(root, path)
            # Bounded: this runs on EVERY Workflow PreToolUse, and `scriptPath` is caller-supplied.
            # A mispointed path at a multi-MB file would spend the hook's whole budget on a read
            # whose pins all sit in the first few KB anyway. But a TRUNCATED scan is an incomplete
            # one: a pin past the cap would be invisible and read to `decide_vocabulary` exactly
            # like a clean script, so the cap reports itself rather than silently passing.
            with open(full, encoding="utf-8", errors="replace") as fh:
                text = fh.read(SCRIPT_READ_CAP + 1)
            if len(text) > SCRIPT_READ_CAP:
                incomplete.append("%s exceeds %dKB" % (os.path.basename(path),
                                                       SCRIPT_READ_CAP // 1024))
            blobs.append((os.path.basename(path), text[:SCRIPT_READ_CAP]))
        except Exception:
            # No claim from THAT FILE -- but pins already collected from the inline blob stand.
            # Returning [] here made an unreadable path ERASE real evidence, and an empty pin list
            # reads to decide_vocabulary exactly like a clean script (instruction_quality 14).
            #
            # NOT escalated to a deny, unlike truncation: this hook resolves `scriptPath` against
            # its own root guess, so "I could not open it" often means the runtime can and the
            # guess was wrong. Denying there would block valid dispatches on a path this hook
            # merely failed to resolve. Truncation is different -- the file WAS found, and the
            # part not read could hold a pin.
            pass
    return [(label, _strip_comments(text)) for label, text in blobs], incomplete


# An object literal's leading run of keys, cut at the first nested brace or template string.
_OBJECT_HEAD_RE = re.compile(r"\{([^{}`]*)")
_STRING_PAIR_RE = re.compile(r"(\w+)\s*:\s*(['\"])([^'\"\n]*)\2\s*(?=,|$)")


def script_jobs(payload):
    """[{label, model, effort, agentType}] for each object literal in a Workflow script whose `label`
    and `model` are plain string literals (an agent() options object or a job-table row). A computed
    label or pin is skipped, never guessed; `effort`/`agentType` are None when not literal."""
    blobs, _ = script_blobs(payload)
    out, seen = [], set()
    for _, text in blobs:
        for head in _OBJECT_HEAD_RE.finditer(text):
            pairs = {m.group(1): m.group(3) for m in _STRING_PAIR_RE.finditer(head.group(1))}
            label, model = pairs.get("label"), pairs.get("model")
            if label and model and label not in seen:
                seen.add(label)
                out.append({"label": label, "model": model, "effort": pairs.get("effort"),
                            "agentType": pairs.get("agentType")})
    return out

# ------------------------------------------------------------------- tool profiles
# A native Workflow child inherits the session's MCP set: the runtime offers no per-child
# MCP restriction, and the engines invent no `agent()` option for one. So a profile resolved here is
# recorded `inherited`, with its effective MCP unknown -- the CALLER's requested set, never a claim
# of enforcement. A profile-sensitive job belongs on the strict sidecar path
# (tools/job_runner.py), which passes --tools/--strict-mcp-config/--mcp-config and records
# `enforcement: strict`. A Workflow engine that launches a job as its row's generated agent type
# (`agentType`, `.claude/agents/<name>.md`) stamps `agent-type` on that job's recorded profile itself;
# nothing here predicts the swap. Proof: tests/test_workflow_tool_profiles.py.
INHERITED = "inherited"
AGENT_TYPE = "agent-type"
STRICT = "strict"          # the sidecar path passes every flag that bounds the child's inventory
ENFORCEMENT_LABELS = (INHERITED, AGENT_TYPE, STRICT)
EFFECTIVE_MCP_UNKNOWN = "unknown/inherited"


def _tp():
    """tools/tool_profiles.py — the one defaults table, resolver and `tools` parser."""
    sys.path.insert(0, os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import tool_profiles
    return tool_profiles


def _delta(raw):
    """(add, remove) from a job's `tools` value. The parser lives in tools/tool_profiles.py."""
    return _tp().tools_delta(raw)


def _tool_list(value):
    """A built-in list from a `base` entry: a CSV string splits like a `-t` list."""
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return []


def profile_request(job):
    """`{kind, add, remove, baseBuiltins}` a declared job asks for, or None when it asks for nothing.

    Nothing declared is not a default: a job that named no kind and no delta has no profile anybody
    chose, and a reader must see that as absent. A delta with no kind is returned with `kind` None, and
    `resolve_request` refuses it.

    `tools.base` carries an `arm` job's task built-in list; `arm` is not a native kind, so a base with
    a kind other than `arm` is refused at resolution.
    """
    kind = str(job.get("kind") or "").strip() or None
    add, remove = _delta(job.get("tools"))
    raw = job.get("tools") if isinstance(job.get("tools"), dict) else {}
    base = _tool_list(raw.get("base"))
    if not kind and not add and not remove and not base:
        return None
    return {"kind": kind, "add": add, "remove": remove, "baseBuiltins": base or None}


def resolve_request(request, table=None, enforcement=None, candidates=None, route="engine"):
    """The resolved profile for a declared request, or a ValueError naming what is wrong.

    A request with no `kind` is refused, whatever else it carries: no tool set is inferred from a
    delta or from brief wording, and a job that writes is an author. A delta must have a covering
    generated agent file (`tool_profiles.native_agent_type`), because `agent()` has no `tools` option.
    """
    tp = _tp()
    table = table or tp.load_table()
    kind = request.get("kind")
    if not kind:
        raise ValueError("no kind: a job names one of %s (guards/tool_profiles.json); a tools delta "
                         "adjusts a kind and never replaces it" % ", ".join(tp.public_kinds(table)))
    profile, _spec, _keys = tp.resolve_kind(
        kind, add=request.get("add") or [], remove=request.get("remove") or [], route=route, table=table,
        base_builtins=request.get("baseBuiltins") or None, candidates=candidates,
        tools_csv=request.get("toolsCsv") or "")
    if route == "engine" and profile.get("agentType"):
        profile["agentType"] = tp.native_agent_type(profile, table)
    profile["enforcement"] = enforcement or INHERITED
    if profile["enforcement"] not in ENFORCEMENT_LABELS:
        raise ValueError("unknown enforcement %r (legal: %s)"
                         % (profile["enforcement"], ", ".join(ENFORCEMENT_LABELS)))
    if profile["enforcement"] == INHERITED:
        profile["effectiveMcp"] = EFFECTIVE_MCP_UNKNOWN
    else:
        profile["effectiveMcp"] = ", ".join(profile.get("mcpServers") or [])
    return profile
