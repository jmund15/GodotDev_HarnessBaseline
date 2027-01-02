#!/usr/bin/env python3
"""What a job is given: the launch flags read into one job, and `child_call`, the environment and command its
`claude -p` child starts with. `Claude` is that client's adapter; the other client's is tools/agy_seat.py `Agy`
(route field `client`). Nothing here starts a job or writes a job file; tools/job_runner.py does.

The transport row (reference/external_models.json) holds what differs between routes. A row with no `baseUrl` and no
`proxy` runs on an Anthropic login or key; a model row whose `apiMode` is `messages` needs no proxy.

    baseUrl             the address
    proxy               the job_proxy.py adapter that serves a row not in the Messages API
    wrapper             the job_proxy.py wrapper a job holds while it runs
    defaultModel        the model a launch with no -m runs
    configDir           the login an Anthropic plan runs on
    credentialVar       the key's name in credentialFile (default ~/.env.ai-worker.cmd); a row with none uses its login
    credentialFallback  the key a row with none populated sends; a `gated` model refuses it
    upstreamKey         the key of a proxied row that has no credentialVar
    credentialEnv       the child variable that carries a direct route's key (default ANTHROPIC_API_KEY)
    childEnv            further variables a direct route's child gets
    childOutputCap      the child's output cap, also held back from the window it declares
    requestHeaders      headers of every request to the address, `{launch}` taking the launch id
    checkCall           true: one small live call proves the endpoint before a launch and in `--check`
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

CLAUDE = Path(__file__).resolve().parents[1]
for _part in ("scripts", "scripts/lib", "hooks", "tools"):
    if str(CLAUDE / _part) not in sys.path:
        sys.path.insert(0, str(CLAUDE / _part))
import model_registry  # noqa: E402
import sidecar_argv  # noqa: E402
import tool_profiles  # noqa: E402

DEFAULT_KEY_FILE = "~/.env.ai-worker.cmd"
PLACEHOLDER_KEYS = ("", "<redacted>", "your-key-here")
PERMISSION_MODES = ("auto", "acceptEdits", "dontAsk", "manual", "plan", "bypassPermissions", "default")
DISCLOSURES = ("bare", "pointer", "full", "none")
PIN_BASES = {pick + "," + spec for pick in ("cell", "room", "owner", "default") for spec in ("tight", "judged")}
EFFORTS = ("low", "medium", "high", "xhigh", "max")
UNATTENDED = CLAUDE / "scripts" / "lib" / "unattended_rail.txt"
# The child gets no wake for a call its client moves to the background, so its Bash default timeout is its wait clamp
# (foreground_wait_guard.wait_clamp_ms): a wait call then holds the whole cache life.
BASH_TIMEOUT_MS = {"5m": "270000", "1h": "600000"}


class Refused(Exception):
    """A launch that starts nothing: its exit code and the lines that say why (the first is the finish row's reason)."""

    def __init__(self, code, *lines):
        super().__init__(lines[0] if lines else "")
        self.code, self.lines = code, lines


# ------------------------------------------------------------------ flags
_FLAG_FIELDS = {"m": "model", "e": "effort", "t": "tools", "B": "base_builtins", "o": "format", "d": "workdir",
                "f": "prompt_file", "T": "timeout", "R": "record", "x": "disallowed", "S": "schema", "r": "resume",
                "p": "perm", "L": "ledger", "l": "label", "G": "kind", "Q": "tier", "Y": "pin_basis",
                "D": "disclosure", "Z": "stall", "P": "progress", "n": "max_turns", "K": "compact_at"}
_FLAG_SWITCHES = {"A": "authorized", "U": "unsuspend", "W": "peak_ok", "M": "long_context", "X": "detach"}
_PATH_FIELDS = ("workdir", "prompt_file", "record", "schema", "progress", "ledger")


def local_path(path):
    """A path flag as this Python opens it: Git Bash's `/c/x` and `/tmp/x` spelled for Windows."""
    if os.name != "nt" or not path.startswith("/"):
        return path
    drive = re.match(r"/([A-Za-z])(?:/|$)", path)
    if drive:
        return drive.group(1).upper() + ":/" + path[3:]
    if path.startswith("/tmp/") or path == "/tmp":
        return (os.environ.get("TEMP") or "/tmp").replace("\\", "/") + path[4:]
    return path


# getopts' spelling of the launch flags: a letter followed by `:` takes a value.
_OPTSTRING = ":m:e:t:n:o:d:f:T:R:x:P:S:sNr:p:L:l:a:G:B:AUWMD:C:Z:K:Y:Q:"
SIDECAR_VALUE_FLAGS = frozenset(re.findall(r"([A-Za-z]):", _OPTSTRING))


def sidecar_flag_pairs(args):
    """([(letter, value), ...], first operand index) read like getopts reads _OPTSTRING.
    Repeated flags remain visible. Parsing stops at `--`, a `--long` option, or the first operand;
    a value-taking flag without a value is represented with None for the caller to reject."""
    pairs, index = [], 0
    while index < len(args):
        token = args[index]
        if not token.startswith('-') or token == '-' or token.startswith('--'):
            return pairs, index
        for pos, letter in enumerate(token[1:], 1):
            if letter in SIDECAR_VALUE_FLAGS:
                rest = token[pos + 1:]
                if rest:
                    pairs.append((letter, rest))
                elif index + 1 < len(args):
                    index += 1
                    pairs.append((letter, args[index]))
                else:
                    pairs.append((letter, None))
                break
            pairs.append((letter, True))
        index += 1
    return pairs, len(args)


def parse(argv, env=None):
    """The job a launch's flags name. Raises Refused(2) with `.job` set on a bad flag, so its record still ends."""
    env = os.environ if env is None else env
    job = SimpleNamespace(
        model=None, effort="", tools="", base_builtins=None, format="json", workdir=os.getcwd(), prompt_file="",
        timeout=env.get("SIDECAR_TIMEOUT") or "", record="", disallowed="Task,Agent,Workflow", schema="", resume="",
        perm="", ledger="__default__", label="", kind="", tier="", pin_basis="", disclosure="",
        stall=env.get("SIDECAR_STALL_SEC") or "900", progress="", max_turns="",
        compact_at=env.get("SIDECAR_COMPACT_AT_TOKENS") or "", persist=True, add_dirs=[], context_files=[],
        words=[], authorized=False, unsuspend=False, peak_ok=False, long_context=False, detach=False, sealed=False)
    flags, at = sidecar_flag_pairs(argv)
    job.words = argv[at:]
    bad = next(("-%s needs a value" % letter if value is None else "unknown flag -%s" % letter
                for letter, value in flags if value is None or value is True and letter not in "sN"
                and letter not in _FLAG_SWITCHES), "")
    if job.words[:1] == ["--"]:
        job.words = job.words[1:]
    elif job.words and job.words[0].startswith("--"):
        bad = bad or "unknown flag " + job.words[0]
    for letter, value in flags:
        if letter in _FLAG_FIELDS and value is not None:
            setattr(job, _FLAG_FIELDS[letter], value)
        elif letter in _FLAG_SWITCHES:
            setattr(job, _FLAG_SWITCHES[letter], True)
        elif letter == "N":
            job.persist = False
        elif letter == "a" and value:
            job.add_dirs.append(local_path(value))
        elif letter == "C" and value:
            job.context_files.append(local_path(value))
        if letter == "r":
            job.persist = True
    for field in _PATH_FIELDS:
        setattr(job, field, local_path(getattr(job, field)))
    # A record is watched through its stream. A caller that asked for `-o json` still reads one result object, so
    # the runner turns the stream back into it at the end.
    job.caller_json = False
    if job.progress:
        job.format = "stream-json"
    elif job.record and job.format in ("json", "stream-json"):
        job.caller_json = job.format == "json" and any(letter == "o" for letter, _ in flags)
        job.progress, job.format = job.record + ".stream", "stream-json"
    if bad:
        refused = Refused(2, "bad usage (%s); flags: reference/sidecar_dispatch.md" % bad)
        refused.job = job
        raise refused
    return job


def apply_kind(job):
    """The kind row sets the disclosure tier and the cache lifetime. `arm` alone states its own disclosure."""
    if not job.kind:
        raise Refused(2, "-G <kind> is required: " + _kind_refusal(""))
    row = tool_profiles.load_table()["kinds"].get(job.kind)
    if not row or "launcher" not in row["routes"]:
        raise Refused(2, _kind_refusal(job.kind))
    if row.get("disclosure"):
        if job.disclosure:
            raise Refused(2, "-D %s refused: disclosure follows the kind: pass -G <kind> and drop -D (only -G arm "
                             "takes -D)" % job.disclosure)
        job.disclosure = row["disclosure"]
    elif not job.disclosure:
        raise Refused(2, "-G %s needs -D <bare|pointer|full|none>: its row carries no disclosure" % job.kind)
    job.cache_ttl = os.environ.get("SIDECAR_CACHE_TTL") or row.get("cacheTtl") or "5m"
    job.sealed = bool(row.get("sealed"))


def sealed_input(job, name, env=None):
    """A sealed kind is handed only what its caller gives it, through these environment inputs; every other kind reads
    none: SC_SETTINGS_JSON, SC_SETTING_SOURCES, SC_STANDING_TEXT (a file), SC_TOOL_FRAME (kept on the record)."""
    return (os.environ if env is None else env).get(name, "") if job.sealed else ""


def caller_settings(job):
    """The sealed caller's own settings object, the base the launch's rows merge into."""
    text = sealed_input(job, "SC_SETTINGS_JSON")
    try:
        if text.strip() and not isinstance(json.loads(text), dict):
            raise ValueError("it is not a JSON object")
    except ValueError as exc:
        raise Refused(2, "SC_SETTINGS_JSON refused: %s" % exc) from None
    return text


def _kind_refusal(kind):
    try:
        tool_profiles.resolve_kind(kind, route="launcher", walk_mcp=False)
    except Exception as exc:
        return str(exc)
    return "unknown kind %r" % kind


def check_values(job):
    """The enumerated flags, shared by a launch and its `--check`."""
    if job.perm and job.perm not in PERMISSION_MODES:
        raise Refused(2, "invalid permission mode '%s' (%s)" % (job.perm, "|".join(PERMISSION_MODES[:-1])))
    if job.disclosure and job.disclosure not in DISCLOSURES:
        raise Refused(2, "invalid disclosure tier '%s' (%s)" % (job.disclosure, "|".join(DISCLOSURES)))
    if job.tier:
        try:
            model_registry.canonical_tier(job.tier)
        except Exception:
            raise Refused(2, "invalid tier '%s' (a tier name from model_registry.py TIER_ORDER, or validation)"
                          % job.tier) from None
    if job.pin_basis and job.pin_basis not in PIN_BASES:
        raise Refused(2, "invalid pin basis '%s' (pick in cell|room|owner|default, spec in tight|judged; e.g. "
                         "-Y cell,tight)" % job.pin_basis)


def check_effort(job):
    if job.effort == "none" and job.proxy:
        import job_proxy
        if job_proxy.PROXIES[job.proxy].pins_effort:
            raise Refused(2, "effort none refused: %s requires an effort rung" % job.proxy)
    if job.effort in ("", "none"):
        return
    if job.effort not in EFFORTS:
        raise Refused(2, "invalid effort '%s' (%s)" % (job.effort, "|".join(EFFORTS)))
    facts = job.facts
    if facts["SC_EFFORT_ERROR"]:
        raise Refused(2, "[sidecar] cannot read effort values for %s: %s" % (job.model, facts["SC_EFFORT_ERROR"]))
    legal = facts["SC_EFFORT_LEGAL"]
    if legal and job.effort not in legal.split("|"):
        raise Refused(2, "effort '%s' is not served by %s (%s); the provider would run another rung under this label"
                      % (job.effort, job.plan, legal))
    # Only a driver that declares a comparison (`sidecar_fanout.py --compare`, a benchmark campaign) pins such a rung.
    if facts["SC_EFFORT_AVOIDED"] and not os.environ.get("SC_COMPARISON"):
        raise Refused(2, "effort '%s' is in %s's registry effort.avoid: %s Pin the ladder's rung."
                      % (job.effort, job.model, facts["SC_EFFORT_AVOIDED"]))


# ------------------------------------------------------------------ route
def default_model(plan, data=None):
    """The model a launch with no -m runs: its route row's `defaultModel`."""
    data = data if data is not None else model_registry.load()
    return (data["transports"].get(model_registry.route_of(plan, data)) or {}).get("defaultModel")


def load_route(job, plan):
    """The paying plan, its row and the registry facts every gate reads (`job.plan`, `.route`, `.facts`, `.model`)."""
    data = model_registry.load()
    if plan not in data["transports"]:
        raise Refused(2, "[sidecar] %s names no plan (python3 .claude/tools/model_registry.py available)" % plan)
    job.plan = plan
    job.model = job.model or default_model(plan, data)
    if not job.model:
        raise Refused(2, "[sidecar] plan %s names no default model: pass -m (python3 .claude/tools/model_registry.py "
                         "available)" % plan)
    job.route = dict(model_registry.transport_meta(job.plan, data))
    route = data["transports"][model_registry.route_of(job.plan, data)]
    for field in ("baseUrl", "childEnv", "checkCall", "credentialEnv", "proxy", "wrapper", "credentialFallback",
                  "upstreamKey", "childOutputCap", "requestHeaders", "longContextTier", "client"):
        if field in route:
            job.route.setdefault(field, route[field])
    job.anthropic = not (job.route.get("baseUrl") or job.route.get("proxy") or job.client != "claude")
    if job.compact_at:
        if not job.anthropic or job.route.get("credentialVar"):
            raise Refused(2, "-K / SIDECAR_COMPACT_AT_TOKENS is supported only on an Anthropic login; %s has no "
                             "compact-point override contract" % job.plan)
        if not re.fullmatch(r"[1-9][0-9]{4,6}", job.compact_at):
            raise Refused(2, "-K / SIDECAR_COMPACT_AT_TOKENS needs an integer compact point in input tokens; the "
                             "window it implies must be 100000..1000000")
        os.environ["SIDECAR_COMPACT_AT_TOKENS"] = job.compact_at  # the registry's window reads it
    login = model_registry.plan_login_facts(plan, data)
    job.config_dir = login["SC_PLAN_CONFIG_DIR"] if job.anthropic else ""
    job.default_login = login["SC_PLAN_DEFAULT_LOGIN"] == "1"
    seat = login.get("SC_SEAT_PLAN") or model_registry._session_plan(data)
    try:
        job.facts = model_registry.launch_facts(
            job.model, plan=job.plan, effort=job.effort or None, long_context=job.long_context,
            client="anthropic" if job.anthropic else None, seat=seat)
    except model_registry.RegistryError as exc:
        raise Refused(2, "[sidecar] cannot resolve -m '%s': %s" % (job.model, exc),
                      "  A launch spends, so it fails closed: no fallback to a hardcoded id.") from None
    job.model, job.alias = job.facts["SC_MODEL"], job.facts["SC_ALIAS"]
    job.api = job.facts["SC_API_MODE"]
    job.proxy = "" if job.api == "messages" else job.route.get("proxy") or ""
    job.wrapper = job.route.get("wrapper") or ""
    # A provider's own address has no Anthropic permission classifier behind `auto`: there the classifier runs on the
    # provider model through the proxy and denies ordinary scratch and test writes.
    job.perm = job.perm or ("bypassPermissions" if job.client == "claude" and not job.anthropic else "auto")


def key_file_value(path, name):
    """The value a CMD-format key file gives `name` (`set NAME=value`, CRLF, optional quotes), or ''."""
    try:
        text = Path(os.path.expanduser(path)).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    found = re.search(r"^[ \t]*set[ \t]+%s=([^\r\n]*)" % re.escape(name), text, re.I | re.M)
    value = found.group(1) if found else ""
    return value[1:-1] if len(value) > 1 and value[0] == value[-1] == '"' else value


def load_credential(job):
    """`job.key`, or Refused(3) naming the variable or the login, never a value."""
    name, job.key = job.route.get("credentialVar"), ""
    if job.proxy and not name:
        import job_proxy
        job.key = job.route.get("upstreamKey") or ""
        job_proxy.PROXIES[job.proxy].login(job)
        return
    if not name:
        login = Path(job.config_dir) / ".credentials.json"
        job.credential_source = str(login)
        if not login.is_file():
            raise Refused(3, "no %s credential at %s — log in once with `claude` under that config dir"
                          % (job.plan, login))
        return
    path = os.path.expanduser(job.route.get("credentialFile") or DEFAULT_KEY_FILE)
    job.credential_source = "key:" + name
    job.key = key_file_value(path, name)
    fallback = job.route.get("credentialFallback")
    if job.key in PLACEHOLDER_KEYS or job.key.startswith("sk-xxx"):
        if not fallback:
            if not os.path.isfile(path):
                raise Refused(3, "%s: credential file missing: %s" % (name, path))
            raise Refused(3, "%s not populated in %s" % (name, path))
        job.key = fallback
    if job.key == fallback and job.facts["SC_AUTH_TIER"] == "gated":
        raise Refused(3, "model %s (%s) is gated: populate %s in %s" % (job.alias, job.model, name, path))


# ------------------------------------------------------------------ what the child reads
def load_prompt(job):
    """`job.prompt`: the brief, then the amendment line and, for an author, its report path, kept as `job.report`
    because a client that judges where a run wrote must accept it."""
    job.report = ""
    if not job.prompt_file:
        job.prompt = " ".join(job.words)
    else:
        if not os.path.isfile(job.prompt_file):
            raise Refused(2, "prompt file not found: %s" % job.prompt_file)
        job.prompt = Path(job.prompt_file).read_bytes().decode("utf-8", "surrogateescape").rstrip("\r\n")
        # hooks/amend_delivery.py reads this path. Absolute: the child may run in another checkout.
        amend = ("\n\nAmendments: the harness delivers %s.amend.md to you when your parent writes or changes it; "
                 "a delivered amendment overrides the brief, and your report names what you applied.")
        job.prompt += "" if job.sealed else amend % os.path.abspath(job.prompt_file)
        if job.kind == "author" and job.record and job.label:
            job.report = os.path.join(os.path.dirname(os.path.abspath(job.record)),
                                      re.sub(r"[^A-Za-z0-9._-]", "_", job.label) + ".md")
            job.prompt += ("\n\nWrite your full report to %s; that file is yours alone, and a report path the brief "
                           "names elsewhere means this one." % job.report)
    if not job.prompt:
        raise Refused(2, "empty prompt")


def resolve_tools(job):
    """The kind's tools with `-t` applied, every named server found in the default login's config."""
    try:
        candidates = tool_profiles.load_registrations("", job.workdir)
        profile, spec, keys = tool_profiles.resolve_kind(
            job.kind, route="launcher", tools_csv=job.tools, candidates=candidates, tier=job.tier or None,
            transport=job.plan, base_builtins=(tool_profiles.split_csv(job.base_builtins)
                                               if job.base_builtins else None))
        job.mcp_config = tool_profiles.strict_mcp_config(keys, candidates)
    except Exception as exc:
        raise Refused(2, "tool_profiles: %s" % exc,
                      "[sidecar] refusing to dispatch: the tool profile is invalid (resolver text above)") from None
    job.profile, job.tool_spec = profile, spec
    job.disallowed = ",".join(part for part in (job.disallowed, ",".join(profile["denyTools"])) if part)


def scratch_file(job, text):
    fd, path = tempfile.mkstemp(prefix="job-")
    with os.fdopen(fd, "wb") as fh:
        fh.write(text.encode("utf-8", "surrogateescape"))
    job.scratch.append(path)
    return path


def appended_text(job, hookless=False):
    """The one system-prompt text a launch appends. An isolated child (`bare`, `pointer`) runs no hooks, so its
    guards ride here, as does a `full` child's whose client runs none (`hookless`); a `none` reader gets its -C files
    alone. A sealed caller's standing text replaces all of it, ahead of its -C files."""
    standing = sealed_input(job, "SC_STANDING_TEXT")
    if standing:
        try:
            parts = [Path(local_path(standing)).read_text(encoding="utf-8")]
        except (OSError, UnicodeError) as exc:
            raise Refused(2, "SC_STANDING_TEXT refused: %s" % exc) from None
        parts += [Path(path).read_text(encoding="utf-8", errors="replace") for path in job.context_files]
        return "\n".join(parts)
    parts = [UNATTENDED.read_text(encoding="utf-8")] if job.disclosure != "none" else [""]
    if job.disclosure in ("bare", "pointer") or (hookless and job.disclosure == "full"):
        import guard_text
        try:
            text = guard_text.guard_text(job.kind, model_registry.rail_tier(job.model))
            parts.append(text + guard_text._driver_notes(job.model))
        except Exception as exc:
            raise Refused(2, "could not assemble guards for kind '%s' (%s) — refusing to dispatch unguarded"
                          % (job.kind, exc)) from None
    if job.disclosure == "pointer":
        memory = CLAUDE / "auto-memory" / "MEMORY.md"
        if not memory.is_file():
            raise Refused(2, "pointer disclosure requires %s" % memory)
        parts.append(memory.read_text(encoding="utf-8"))
    for path in job.context_files:
        parts.append(Path(path).read_text(encoding="utf-8", errors="replace"))
    return "\n".join(parts)


def settings_text(job):
    """The child's one `--settings` value (scripts/lib/launch_settings.py owns the rows)."""
    import launch_settings
    held = job.facts.get("SC_AC_AUTO_COMPACT_WINDOW")
    try:
        text, warnings = launch_settings.merge(
            caller_settings(job), str(CLAUDE), job.kind, job.prompt_file, job.workdir, job.record, job.progress,
            job.model if held else "", ",".join(job.profile["builtins"]), sealed=job.sealed)
    except launch_settings.SettingsError as exc:
        raise Refused(2, str(exc)) from None
    for line in warnings:
        print(line, file=sys.stderr)
    return text


def declared_window(job):
    """The window a child off Anthropic is told: the client assumes 200,000 tokens for an id it does not know. A route
    that holds its output cap back declares that much less, because its provider enforces input + output <= window."""
    window = str(job.facts["SC_WINDOW_MAX" if job.long_context else "SC_WINDOW_DEFAULT"] or "")
    if not window.isdigit():
        return ""
    reserve = int(job.max_output) if job.route.get("childOutputCap") and job.max_output.isdigit() else 0
    return str(int(window) - reserve if int(window) > reserve * 2 else int(window))


def output_cap(job, env=None):
    env = os.environ if env is None else env
    asked = env.get("SIDECAR_MAX_OUTPUT_TOKENS") or ""
    if re.fullmatch(r"[1-9][0-9]*", asked):
        return asked
    if asked:
        print("[sidecar] SIDECAR_MAX_OUTPUT_TOKENS is not a positive number; using the registry cap", file=sys.stderr)
    return str(job.route.get("childOutputCap") or job.facts["SC_MAX_OUTPUT_REGISTRY"] or "")


# ------------------------------------------------------------------ the call
def _scrubbed(env):
    """The parent's environment without its own login, address, transport and launch inputs. A child that inherits a
    host CLAUDE_* or ANTHROPIC_* name can bill another account; one that inherits an SC_ input reads the parent's; one
    that inherits REAP_JOB_ID passes it to a worker it detaches, which `launch_scan.py end-seat` then stops with the job."""
    return {k: v for k, v in env.items()
            if not k.startswith(("CLAUDE", "ANTHROPIC")) and (not k.startswith("SC_") or k == "SC_LABEL")
            and k not in ("SIDECAR_LAUNCH_ID", "SIDECAR_SEAT_LAUNCH_ID", "SIDECAR_CHECK_OWNER", "REAP_JOB_ID",
                          "SIDECAR_COMPACT_AT_TOKENS", "SIDECAR_REVIEW_CLAIM", "SIDECAR_TIMEOUT", "SIDECAR_STALL_SEC",
                          "SIDECAR_MAX_OUTPUT_TOKENS", "SIDECAR_CACHE_TTL")}


def _shared_env(job, env):
    out = _scrubbed(env)
    if job.sealed:  # a launch from inside a job inherits the limit this runner gave that job
        out.pop("BASH_DEFAULT_TIMEOUT_MS", None)
    out["CLAUDE_CODE_ENTRYPOINT"] = "cli"  # `claude-desktop` makes the child use the host's login
    if "PWD" in out:  # an inherited one names the caller's directory
        out["PWD"] = job.run_cwd.replace("\\", "/")
    if job.profile.get("gitInstructions") == "off":
        out["CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS"] = "1"
    if job.disclosure == "none":
        out.update(CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", CLAUDE_CODE_DISABLE_CLAUDE_MDS="1")
    for name, value in (
            ("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS", env.get("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS")),
            ("SIDECAR_PARENT_SESSION_ID", job.parent_session),  # tools/reap.py proves the child is this session's
            # git's commit-msg hook stamps it on the child's commits, so their reds reach the session that lands them:
            # the one that launched the first job, by its remote link, else by its id
            ("SIDECAR_PARENT_BRIDGE_ID", env.get("SIDECAR_PARENT_BRIDGE_ID") or env.get("CLAUDE_CODE_BRIDGE_SESSION_ID")
             or env.get("CLAUDE_CODE_SESSION_ID")),
            ("CLAUDE_CODE_SIDECAR_PROMPT_FILE",
             os.path.abspath(job.prompt_file).replace("\\", "/") if job.prompt_file else ""),
            ("CLAUDE_CODE_SIDECAR_LABEL", job.label),
            ("SIDECAR_LAUNCH_ID", job.launch_id), ("SIDECAR_SEAT_LAUNCH_ID", job.launch_id),
            ("CLAUDE_CODE_SIDECAR", job.plan), ("CLAUDE_CODE_TRANSPORT", job.plan),
            ("CLAUDE_CODE_SIDECAR_KIND", job.kind), ("CLAUDE_CODE_SIDECAR_RUNS", env.get("SC_JOB_RUNS")),
            ("CLAUDE_CODE_MAX_OUTPUT_TOKENS", job.max_output)):
        if value:
            out[name] = value
    if env.get("BENCH_ARM"):  # a bench arm's tools run below normal; the client keeps its priority
        out["CLAUDE_CODE_SHELL_PREFIX"] = (CLAUDE / "scripts/lib/below_normal_shell.sh").as_posix()
    if job.kind == "bench-score" and job.prompt_file:
        out["HARNESS_WORKFLOW_ARGS_OWNER"] = "drift_guard"  # hooks/workflow_provider_guard.py then injects nothing
    return out


def _route_env(job):
    """What the route adds. No address and no token is what sends a child to Anthropic itself."""
    row, facts = job.route, job.facts
    out = {"ANTHROPIC_API_KEY": "", "ANTHROPIC_SMALL_FAST_MODEL": child_model(job)[1],
           "CLAUDE_CODE_SUBAGENT_MODEL": child_model(job)[1], **row.get("childEnv", {})}
    if job.proxy:
        # The child gets the job's own proxy and its token; the upstream key stays with the proxy.
        import job_proxy
        out.update(job_proxy.PROXIES[job.proxy].child_env(job), ANTHROPIC_BASE_URL=job.proxy_url,
                   ANTHROPIC_AUTH_TOKEN=job.proxy_token, **job.held_env)
        if job.window:
            out["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = job.window
        return out
    if not job.anthropic:
        # The client appends /v1/messages itself.
        out.update(ANTHROPIC_BASE_URL=re.sub(r"/v1$", "", row["baseUrl"]), ANTHROPIC_AUTH_TOKEN="")
        if job.window:
            out["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = job.window
    else:
        out["CLAUDE_CODE_PROMPT_CACHE_TTL"] = job.cache_ttl
        if not job.sealed:
            out["BASH_DEFAULT_TIMEOUT_MS"] = BASH_TIMEOUT_MS[job.cache_ttl]
        if not job.default_login:
            out["CLAUDE_CONFIG_DIR"] = job.config_dir
        for name, fact in (("CLAUDE_CODE_AUTO_COMPACT_WINDOW", "SC_AC_AUTO_COMPACT_WINDOW"),
                           ("CLAUDE_CODE_MAX_CONTEXT_TOKENS", "SC_AC_MAX_CONTEXT_TOKENS")):
            if facts[fact]:
                out[name] = str(facts[fact])
    if job.key:
        out[row.get("credentialEnv") or "ANTHROPIC_API_KEY"] = job.key
    return out


def child_model(job):
    """(`--model`, the plain id its small-fast and subagent calls use)."""
    if job.proxy:
        return job.model, job.model  # the proxy serves the requested id and no other
    if not job.anthropic:
        return job.facts["SC_UPSTREAM"], job.facts["SC_UPSTREAM"]
    return job.facts["SC_AC_CLIENT_MODEL"], job.model


def check_window(job):
    """Refuse a cache lifetime or an Anthropic window the child cannot be given."""
    if not job.anthropic:
        return
    if job.cache_ttl not in BASH_TIMEOUT_MS:
        raise Refused(2, "invalid cache TTL '%s' (SIDECAR_CACHE_TTL: 5m|1h)" % job.cache_ttl)
    if job.facts["SC_AC_ERROR"] or not job.facts["SC_AC_CLIENT_MODEL"]:
        raise Refused(2, "cannot resolve Anthropic client window for %s: %s"
                      % (job.model, job.facts["SC_AC_ERROR"] or "the registry facts carry none"))


def child_call(job, claude, resume="", env=None):
    """(environment, command) of the child. The prompt goes on stdin: Windows caps a command line near 32 KB. The key
    goes in the environment, never on a command line another process can read."""
    env = os.environ if env is None else env
    sources = sealed_input(job, "SC_SETTING_SOURCES", env)
    env = dict(_shared_env(job, env), **_route_env(job))
    if sources:
        env["CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD"] = "1"  # the --add-dir roots keep their instructions
    builtins = [name for name in (part.split("(")[0].strip() for part in job.profile["builtins"])
                if name and not name.startswith("mcp__")]
    argv = [*claude, "-p", "--model", child_model(job)[0]]
    pinned = False
    if job.proxy:
        import job_proxy
        pinned = job_proxy.PROXIES[job.proxy].pins_effort
    argv += ["--effort", job.effort] if job.effort not in ("", "none") and not pinned else []
    argv += ["--output-format", job.format] + (["--verbose"] if job.format == "stream-json" else [])
    # --allowedTools only pre-approves; --tools is what the child has.
    argv += ["--allowedTools", job.tool_spec, "--tools", ",".join(builtins)]
    argv += ["--strict-mcp-config", "--mcp-config", json.dumps(job.mcp_config, separators=(",", ":"))]
    argv += ["--disallowedTools", job.disallowed] if job.disallowed else []
    argv += ["--append-system-prompt-file", job.append_file.replace("\\", "/")]
    argv += ["--max-turns", job.max_turns] if job.max_turns else []
    argv += [] if job.persist else ["--no-session-persistence"]
    argv += ["--resume", resume or job.resume] if resume or job.resume else []
    argv += ["--permission-mode", job.perm]
    if job.schema:
        argv += ["--json-schema", Path(job.schema).read_text(encoding="utf-8").rstrip("\r\n")]
    argv += ["--settings", job.settings] if job.settings else []
    argv += ["--setting-sources", sources] if sources else []
    for path in (job.workdir, *job.add_dirs):
        argv += ["--add-dir", path]
    return env, argv


def claude_command(env=None):
    """The client as a command list, or Refused(4). A program that starts this one may lack the profile's PATH, so the
    install folders are named too. A shell script (a proof's stub) runs under Git Bash."""
    import shutil
    env = os.environ if env is None else env
    home = os.path.expanduser("~")
    found = env.get("CLAUDE_BIN") or shutil.which("claude", path=env.get("PATH")) or next(
        (path for path in (os.path.join(home, ".local", "bin", "claude.exe" if os.name == "nt" else "claude"),
                           os.path.join(home, "AppData", "Roaming", "npm", "claude.cmd")) if os.path.isfile(path)), None)
    if not found:
        raise Refused(4, "claude CLI not found (set CLAUDE_BIN)")
    try:
        with open(found, "rb") as fh:
            first = fh.readline(200)
    except OSError:
        return [found]
    if os.name == "nt" and first.startswith(b"#!") and b"sh" in first:
        import _msys
        return [_msys.bash(), found.replace("\\", "/")]
    return [found]


def probe_endpoint(job):
    """One 16-token call on the row's own address and surface, with the key and headers a job sends: a catalog cannot
    show a refused key or header."""
    if not job.route.get("checkCall"):
        return
    import urllib.error
    import urllib.request
    import job_proxy
    model = job.facts["SC_UPSTREAM"]
    wait = int(os.environ.get("OC_PROBE_TIMEOUT_SEC") or 60)
    base, ask = job.route["baseUrl"], "Reply with the single word OK."
    headers = {"Content-Type": "application/json", **job_proxy.request_headers(job)}
    body = {"model": model, "max_tokens": 16, "messages": [{"role": "user", "content": ask}]}
    if job.api == "messages":
        url = re.sub(r"/v1$", "", base) + "/v1/messages"
        headers.update({"x-api-key": job.key, "anthropic-version": "2023-06-01"})
    else:
        headers["Authorization"] = "Bearer " + job.key
        url = base + ("/responses" if job.api == "responses" else "/chat/completions")
        if job.api == "responses":
            body = {"model": model, "input": ask, "max_output_tokens": 16}
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=wait) as answer:
            status, text = answer.status, ""
            answer.read()
    except urllib.error.HTTPError as exc:
        status, text = exc.code, " ".join(exc.read(160).decode("utf-8", "replace").split())
    except OSError as exc:
        late = isinstance(getattr(exc, "reason", exc), TimeoutError)
        raise Refused(sidecar_argv.ENDPOINT_DOWN_EXIT, "UNAVAILABLE (live probe on %s: %s: %s)"
                      % (model, "no answer within %ds" % wait if late else "the call failed", exc)) from None
    if status != 200:
        raise Refused(sidecar_argv.ENDPOINT_DOWN_EXIT if status == 429 or status >= 500 else 3,
                      "UNAVAILABLE (live probe on %s answered HTTP %d: %s -- the call path refuses it)"
                      % (model, status, text))


class Claude:
    """The `claude -p` client. Every client answers these, the admit half before anything starts:
    refuse_flags(argv, check), check_kind(job), find(job) -> program, load_credential(job, check), prove(job, check),
    shape(job), declared_window(job); the run half: prepare(job), call(job, resume) -> (env, argv), stdin(job),
    stdout(out), stderr() (None leaves the child the runner's own), watched(job), bound(job),
    follow(job, proc, path), result(job, code, text) -> (code, output); and ok_line(job, probed),
    refusal_output(code), login_help(job, unauthorized), and resumable(job) -> (session, reason) of an ended run that
    `call(job, session)` can go on with, else (None, None)."""

    def resumable(self, job):
        import sidecar_resume_check
        return (sidecar_resume_check.classify(job.output.splitlines()) if job.format == "stream-json"
                else (None, None))

    def refuse_flags(self, argv, check=False):
        pass

    def check_kind(self, job):
        pass

    def find(self, job):
        return claude_command()

    def load_credential(self, job, check=False):
        load_credential(job)
        if job.proxy:
            import job_proxy
            job_proxy.PROXIES[job.proxy].ready(job, **({"check": True} if check else {}))

    def prove(self, job, check=False):
        probe_endpoint(job)

    def shape(self, job):
        job.max_output = output_cap(job)
        job.window = "" if job.anthropic else declared_window(job)
        job.append_file = scratch_file(job, appended_text(job))
        job.append_chars = len(Path(job.append_file).read_text(encoding="utf-8", errors="replace"))
        job.settings = settings_text(job)
        job.run_cwd = job.workdir
        if job.disclosure != "full":
            job.run_cwd = tempfile.mkdtemp(prefix="job-")
            job.scratch.append(job.run_cwd)

    def declared_window(self, job):
        return job.window or str(job.facts.get("SC_CONTEXT_TOKENS") or job.facts["SC_WINDOW_DEFAULT"] or "")

    def prepare(self, job):
        pass

    def call(self, job, resume=""):
        return child_call(job, job.program, resume)

    def stdin(self, job):
        return job.prompt.encode("utf-8", "surrogateescape") + b"\n"

    def stdout(self, out):
        return out

    def stderr(self):
        return None

    def watched(self, job):
        return job.format == "stream-json"

    def bound(self, job):
        return int(job.timeout) if job.timeout else None

    def follow(self, job, proc, path):
        return None

    def result(self, job, code, text):
        return code, text.rstrip("\r\n")

    def ok_line(self, job, probed):
        return "OK (model=%s endpoint=%s cred=%s %s)" % (
            job.model, job.route.get("baseUrl") or (job.proxy + "-proxy" if job.proxy else "anthropic-direct"),
            job.credential_source, probed)

    def refusal_output(self, code):
        return ""

    def login_help(self, job, unauthorized):
        if not unauthorized:
            return ""
        if job.proxy:
            import job_proxy
            return "[sidecar] 401 through the %s proxy on plan %s. %s." % (job.proxy, job.plan,
                                                                          job_proxy.PROXIES[job.proxy].auth_fix())
        return ("[sidecar] 401 on plan %s. This launch authenticates with %s; no other credential is involved. %s, then "
                "re-run its launcher with --check." % (job.plan, job.credential_source, (
                    "Check that the key in that file is still valid" if job.key else
                    "Run `claude` interactively once%s to refresh the login"
                    % ("" if job.default_login else " with CLAUDE_CONFIG_DIR=" + job.config_dir))))


def client(name):
    """The adapter a route row's `client` names."""
    if name == "agy":
        import agy_seat
        return agy_seat.Agy()
    return Claude()
