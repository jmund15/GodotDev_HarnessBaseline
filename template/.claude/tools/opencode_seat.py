"""The free OpenCode CLI seat's decisions, computed from facts in process.

`scripts/opencode_run_sidecar.sh` owns the run itself: files, subprocesses, the shared gate ladder.
Every choice that is a function of facts lives here, so a proof drives the choice directly instead
of spawning the launcher: the flag and shape refusals, the permission config and its probe verdict,
the schema gate, the attached-file read caps, the catalog verdict, and the parse of the CLI's event
stream, its rescue decision and its attestation.

The launcher calls the `main()` subcommands and the shell stays orchestration. A refusal the launcher
routes through `sc_die` prints on stdout and exits 2 (stderr plus the finish row's reason); every other
failure prints on stderr, because the launcher captures stdout as the subcommand's answer.
"""
import json
import pathlib
import posixpath
import re
import sys


class SeatError(Exception):
    """A refusal the launcher reports verbatim."""


# ---------------------------------------------------------------- flags and dispatch shape

def validate_flags(argv, valued, switches):
    """The token walk `oc_validate_flags` did: (record path or None, refusal or None).

    `-r` is refused by name; a valued flag takes the next token, and `-R`'s value is the record;
    a `--` ends parsing; any other `-` token is refused."""
    valued, switches = set(valued.split()), set(switches.split())
    record, previous, takes_value = None, "", False
    for token in argv:
        if takes_value:
            if previous == "-R":
                record = token
            takes_value = False
            continue
        previous = token
        if token == "-r":
            return record, "-r refused: resume is not served by the free CLI seat"
        if token == "--":
            break
        if token.startswith("-"):
            if len(token) == 2 and token in valued:
                takes_value = True
                continue
            if len(token) == 2 and token in switches:
                continue
            return record, f"flag {token} refused: the free CLI seat does not serve it"
    if takes_value:
        return record, "missing flag value"
    return record, None


# `lens` is retired (tool_profiles.RETIRED_KINDS): it passes here so `sc_resolve_tools`, the one kind
# owner, refuses it with its replacement instead of this list speaking for a kind it does not know.
SERVED_SHAPES = ("scout", "lens", "reviewer", "author", "judge", "gate", "arm")


def precheck(shape, base_builtins, schema_file, workdir, context_files):
    """The refusals between flag parsing and tool resolution: the served kinds, the arm-only `-B`,
    the reviewer's schema, and the paths a later stage would read. `None` when the dispatch may run."""
    if shape not in SERVED_SHAPES:
        return (f"-G {shape or '(missing)'} refused: the free CLI seat serves scout, reviewer, "
                "author, judge, gate and arm only")
    if base_builtins and shape != "arm":
        return f"-B refused: it is the arm kind's task base list, not a flag of -G {shape}"
    if shape == "reviewer" and not schema_file:
        return "-G reviewer requires -S <schema>"
    if not pathlib.Path(workdir).is_dir():
        return f"-d directory missing: {workdir}"
    if schema_file and not pathlib.Path(schema_file).is_file():
        return f"-S schema missing: {schema_file}"
    for path in context_files:
        if not pathlib.Path(path).is_file():
            return f"-C file missing: {path}"
    return None


TOOL_TABLE = {"read": "read", "glob": "glob", "grep": "grep", "websearch": "websearch",
              "webfetch": "webfetch", "edit": "edit", "write": "edit", "multiedit": "edit",
              "notebookedit": "edit", "bash": "bash", "todowrite": "todowrite"}
TOOL_ORDER = ["read", "glob", "grep", "websearch", "webfetch", "edit", "bash", "todowrite"]


def seat_drops_bash(kind_row):
    """A kind that holds Bash only as a read-only grant: the CLI has no hooks, so the seat drops the
    shell rather than offer a write it cannot deny. `gate` keeps Bash; a `writes` kind keeps it."""
    return bool(kind_row.get("builtins") and "Bash" in (kind_row.get("builtins") or [])
                and not kind_row.get("writes") and kind_row.get("guard") != "gate")


def allowed_tools(resolved, disallowed, drops_bash):
    """The CLI permission names a job may use, in a fixed order, from the resolved built-ins through
    the closed name table, less `-x`. A name with no mapping refuses."""
    allowed = set()
    for name in filter(None, (n.strip() for n in (resolved or "").split(","))):
        if name.lower().startswith("mcp__"):
            continue
        mapped = TOOL_TABLE.get(name.lower())
        if mapped is None:
            raise SeatError(f'{name} refused: the free CLI seat has no permission for it (it serves Read, Glob, '
                            'Grep, Edit, Write, MultiEdit, NotebookEdit, Bash, TodoWrite, WebSearch and WebFetch)')
        allowed.add(mapped)
    # A `-x` name with no CLI counterpart (Task, Agent, mcp__*) is a no-op: the seat never offers it.
    allowed -= {TOOL_TABLE[name.lower()] for name in (disallowed or "").split(",")
                if name and name.lower() in TOOL_TABLE}
    if drops_bash:
        allowed.discard("bash")
    return ",".join(t for t in TOOL_ORDER if t in allowed)


def record_seat_drops(profile, allowed, drops_bash):
    """The run record's tool profile: the built-ins it launched with, no servers, and what the seat withheld.

    A tool is dropped when the resolved built-ins asked for it and `allowed` does not carry it, so the
    record states what the seat actually allowed rather than a rule keyed on the shape."""
    profile = json.loads(json.dumps(profile))
    granted = set(filter(None, (allowed or "").split(",")))
    dropped = []
    for name in profile.get("builtins") or []:
        mapped = None if name.lower().startswith("mcp__") else TOOL_TABLE.get(name.lower())
        if mapped and mapped not in granted and mapped not in dropped:
            dropped.append(mapped)
    profile["seatDropped"] = {"mcpServers": profile.get("mcpServers") or [], "tools": dropped}
    if drops_bash:
        profile["builtins"] = [b for b in profile.get("builtins") or [] if b != "Bash"]
    profile["mcpServers"] = []
    profile["mcpRegistrations"] = {}
    return profile


def seat_policy(shape, resolved, disallowed, profile, profiles):
    """Everything after tool resolution: the seat's drops, the allowed names and the agent name a
    write shape takes. `profiles` is guards/tool_profiles.json's parsed kinds table."""
    drops_bash = seat_drops_bash(profiles.get(shape) or {})
    allowed = allowed_tools(resolved, disallowed, drops_bash)
    agent = "sidecar-readonly"
    if shape in ("arm", "author") or any(t in allowed.split(",") for t in ("edit", "bash")):
        agent = "sidecar-scoped"
    return {"allowed": allowed, "agent": agent, "dropsBash": drops_bash,
            "toolProfile": record_seat_drops(profile, allowed, drops_bash)}


# The launcher whose seat this module configures; a registry transport whose `launcher` names it runs here.
LAUNCHER = "opencode_run_sidecar.sh"


def seat_profile(profile, kind_row):
    """The tools a job of `kind_row` holds on this seat: `profile` as `seat_policy` records it, without a read-only
    kind's Bash and with no MCP server. A planner checks a job's declared operations against it before launch."""
    resolved = ",".join(n for n in profile.get("builtins") or [] if n.lower() in TOOL_TABLE)
    drops_bash = seat_drops_bash(kind_row)
    return record_seat_drops(profile, allowed_tools(resolved, "", drops_bash), drops_bash)


# ---------------------------------------------------------------- the CLI permission config

def _forward(path):
    return path.replace("\\", "/").rstrip("/")


def _back(path):
    return _forward(path).replace("/", "\\")


def named_in_command(path, directory):
    plain = _forward(path)
    spelled = [plain, _back(path)]
    if re.match(r"^[A-Za-z]:/", plain):
        spelled.append("/" + plain[0].lower() + plain[2:])
    patterns = []
    for spelling in spelled:
        stops = [" ", '"', "'", ";", "&", "|", ")"] + (["\\" if "\\" in spelling else "/"] if directory else [])
        patterns += ["*" + spelling] + ["*" + spelling + stop + "*" for stop in stops]
    return patterns


def _forbidden(value):
    """The tree-name fragments a project forbids its seats, from a `|`-joined string."""
    return [name for name in (value or "").split("|") if name]


def _forbidden_split(forbidden, root):
    """The fragments split by where the root sits: one that contains the root cannot be denied wholesale
    (that would deny the root's own commands), so its deny is emitted before the root allow; every other
    is emitted after, so a command naming both the root and that tree is still denied."""
    folded = _forward(root or "").lower()
    containing = [name for name in forbidden if name.lower() in folded]
    elsewhere = [name for name in forbidden if name.lower() not in folded]
    return containing, elsewhere


def permission_config(agent, allowed, root, extras, forbidden=""):
    """The per-dispatch CLI config: every denial is a pattern rule over `*`/`**`, because a bare
    "deny" removes the tool from the request and the free tier refuses that with a 403. `forbidden`
    is a `|`-joined list of tree-name fragments the project's seats must not reach."""
    allowed = set(filter(None, (allowed or "").split(",")))
    extras = [e for e in (extras or "").split("|") if e]
    containing, elsewhere = _forbidden_split(_forbidden(forbidden), root)
    deny_every_call = {"*": "deny", "**": "deny"}
    permission = {"*": dict(deny_every_call),
                  "read": ({"*": "allow", "*.env": "deny", "*.env.*": "deny", "*.env.example": "allow"}
                           if "read" in allowed else dict(deny_every_call))}
    for name in ("glob", "grep"):
        permission[name] = "allow" if name in allowed else dict(deny_every_call)
    # The CLI schema takes only an action string for these two (a pattern map is "Expected
    # PermissionActionConfig"), so a removed one is left to the `*` deny, which keeps it offered.
    for name in ("websearch", "webfetch"):
        if name in allowed:
            permission[name] = "allow"
    if "edit" in allowed:
        permission["edit"] = {"*": "allow"}
    if "bash" in allowed:
        rules = {"*": "allow"}
        rules.update({f"*{name}*": "deny" for name in containing})
        rules.update({p: "allow" for p in named_in_command(root, True)})
        rules.update({f"*{name}*": "deny" for name in elsewhere})
        for extra in extras:
            rules.update({p: "allow" for p in named_in_command(extra, False)})
        rules.update({p: "deny" for p in ("*git *fetch*", "*git *remote*", "*git *clone*", "*git *push*",
                                          "*git *pull*", "*git *submodule update*", "*ls-remote*")})
        permission["bash"] = rules
    if "todowrite" in allowed:
        permission["todowrite"] = "allow"
    if root:
        outside = {"*": "deny", _forward(root) + "/**": "allow", _back(root) + "\\**": "allow"}
        for extra in extras:
            folder = _forward(extra).rsplit("/", 1)[0]
            outside.update({folder + "/*": "allow", folder.replace("/", "\\") + "\\*": "allow"})
        permission["external_directory"] = outside
    return {"agent": {agent: {"mode": "primary", "permission": permission}}}


def permission_gate_error(agent_text, rc, allowed, root, extras, forbidden=""):
    """The probe verdict: `None` when every offered tool resolves to the intended action, else the
    reason it does not. A dropped tool is refused because that is what draws the free tier's 403.
    `forbidden` is the same `|`-joined list `permission_config` was given, so the checks derive from
    the one source."""
    if rc != 0:
        return f"permission probe failed (exit {rc}): {agent_text[-300:]!r}"
    try:
        agent = json.loads(agent_text)
    except ValueError as exc:
        return f"permission probe failed (unparseable answer: {exc})"
    rules = agent.get("permission") or []
    allowed = set(filter(None, (allowed or "").split(",")))
    extras = [e for e in (extras or "").split("|") if e]
    containing, elsewhere = _forbidden_split(_forbidden(forbidden), root)
    edit_tools = {"edit", "write", "patch", "multiedit", "apply_patch"}
    path_tools = {"read", "glob", "grep", "edit"}

    def match(pattern, value):
        return re.fullmatch(".*".join(re.escape(p) for p in pattern.split("*")).replace(r"\?", "."), value, re.S) is not None

    def action(permission, target):
        hit = [r for r in rules if match(r["permission"], permission) and match(r.get("pattern", "*"), target)]
        return hit[-1]["action"] if hit else "ask"

    def fold(value):
        return value.replace("\\", "/").rstrip("/").lower()

    def outside(target):
        if not re.match(r"^([A-Za-z]:)?[\\/]", target):
            return False
        here = fold(target)
        return not (here == fold(root) or here.startswith(fold(root) + "/") or here in {fold(e) for e in extras})

    def resolve(tool, target):
        permission = "edit" if tool in edit_tools else tool
        if root and permission in path_tools and outside(target):
            return "external_directory", action("external_directory", target.replace("\\", "/").rsplit("/", 1)[0] + "/*")
        return permission, action(permission, target)

    offered = agent.get("tools") or {}
    dropped = sorted(t for t, on in offered.items() if not on)
    if dropped:
        return f"permission config drops tools {dropped} from the request; the free tier refuses that"

    checks = []
    for tool in sorted(set(offered) | {"bash", "edit", "task", "external_directory"}):
        permission = "edit" if tool in edit_tools else tool
        on = permission in allowed
        verdict = "allow" if on else "deny"
        if not root:
            checks += [(tool, target, verdict) for target in ("src/x.cs", "rm -rf .", "general")]
        elif permission in path_tools:
            checks += [(tool, root + "/src/x.cs", verdict), (tool, "src/x.cs", verdict),
                       (tool, "C:/Users/gate-outside/x.txt", "deny")]
            if permission == "read":
                checks += [(tool, extra, verdict) for extra in extras]
        elif permission == "bash":
            if on:
                checks += [(tool, "ls src", "allow"), (tool, f"ls {root}/src", "allow"), (tool, f'cd "{root}" && ls', "allow")]
                checks += [(tool, f"sed -n 1,5p {extra}", "allow") for extra in extras]
                checks += [(tool, command, "deny") for command in (
                    "git fetch origin", "git -C . fetch origin", "git -c k=v fetch", "bash -c 'git fetch origin'",
                    "env git fetch", "git pull", "git ls-remote", "git push origin main", "git clone https://x/y")]
                if containing:
                    checks.append((tool, f"cat {root}0/raw.json", "deny"))
                for name in elsewhere:
                    checks += [(tool, f"cat C:/Users/gate-outside/{name}/x.md", "deny"),
                               (tool, f"cat /c/gate-outside/{name}/x.md", "deny"),
                               (tool, f"cp {root}/a C:/Users/gate-outside/{name}/a", "deny")]
                if extras:
                    checks.append((tool, f"git fetch origin # {extras[0]}", "deny"))
            else:
                checks += [(tool, target, "deny") for target in ("ls src", "git fetch origin")]
        elif permission == "external_directory":
            checks += [(tool, root + "/x/*", "allow"), (tool, "C:/Users/gate-outside/*", "deny")]
        elif permission in ("todowrite", "websearch", "webfetch"):
            checks.append((tool, "x", verdict))
        else:
            checks.append((tool, "general", verdict))
    wrong = []
    for tool, target, want in checks:
        consulted, got = resolve(tool, target)
        if got != want:
            wrong.append(f"{tool}:{target}={got} via {consulted} (want {want})")
    if wrong:
        return ("effective permission differs from the " + ("scoped" if root else "read-only") +
                " policy: " + "; ".join(wrong[:8]))
    return None


# ---------------------------------------------------------------- catalog, schema and read caps

def catalog_error(listing_text, upstream, effort, rc):
    """The live CLI catalog is the authority for price and variants: a row whose upstream id is
    absent, priced above zero, or asked for a variant it does not serve refuses. `None` when free."""
    if rc != 0:
        return f"catalog probe failed (exit {rc}): {listing_text[-300:]!r}"
    blocks = re.split(r"^opencode/(\S+)\r?\n", listing_text, flags=re.M)
    catalog = {}
    for i in range(1, len(blocks), 2):
        try:
            catalog[blocks[i]] = json.loads(blocks[i + 1])
        except ValueError:
            pass
    info = catalog.get(upstream)
    if info is None:
        return f"opencode/{upstream} is absent from the live CLI catalog"
    cost = info.get("cost") or {}
    priced = {k: v for k, v in cost.items() if k != "cache" and v} | {
        f"cache.{k}": v for k, v in (cost.get("cache") or {}).items() if v}
    if priced or not cost:
        return f"opencode/{upstream} is not free in the live catalog ({cost!r}); the free seat refuses it"
    variants = sorted((info.get("variants") or {}).keys())
    if effort and effort != "none" and effort not in variants:
        return f"-e {effort} refused: opencode/{upstream} serves variants {variants or 'none'}"
    return None


SCHEMA_KEYWORDS = {"type", "description", "additionalProperties", "required", "properties", "items",
                   "enum", "pattern", "oneOf", "minItems"}


def schema_refusal(text):
    """The attached schema's keyword gate: `None` when every keyword is one the seat enforces."""
    def visit(rule):
        if not isinstance(rule, dict):
            raise ValueError("schema node must be an object")
        extra = set(rule) - SCHEMA_KEYWORDS
        if extra:
            raise ValueError("unsupported schema keyword: " + ", ".join(sorted(extra)))
        if "minItems" in rule and (not isinstance(rule["minItems"], int) or isinstance(rule["minItems"], bool)
                                   or rule["minItems"] < 0):
            raise ValueError("minItems must be a non-negative integer")
        if not isinstance(rule.get("additionalProperties", False), bool):
            raise ValueError("additionalProperties must be a boolean")
        for child in (rule.get("properties") or {}).values():
            visit(child)
        if "items" in rule:
            visit(rule["items"])
        if "oneOf" in rule:
            branches = rule["oneOf"]
            if not isinstance(branches, list) or not branches:
                raise ValueError("oneOf must be a non-empty schema array")
            for child in branches:
                visit(child)
    try:
        visit(json.loads(text))
    except (ValueError, OSError) as exc:
        return f"-S schema refused: {exc}"
    return None


def read_cap_refusal(data):
    """The CLI's read tool cuts a line past 2000 chars, a file past 2000 lines or 51200 bytes, so such
    an attachment can never attest: refuse it before any model call. `None` when it fits."""
    lines = data.decode("utf-8", "replace").splitlines()
    long = next((n for n, line in enumerate(lines, 1) if len(line) > 2000), None)
    if long:
        return f"line {long} is {len(lines[long - 1])} chars (cap 2000)"
    if len(lines) > 2000:
        return f"{len(lines)} lines (cap 2000)"
    if len(data) > 51200:
        return f"{len(data)} bytes (cap 51200)"
    return None


# ---------------------------------------------------------------- the event parse

def _events(raw_text):
    events = []
    for line in raw_text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _validate_answer(value, rule, where="$"):
    if "oneOf" in rule:
        matches = 0
        for branch in rule["oneOf"]:
            try:
                _validate_answer(value, branch, where)
            except ValueError:
                continue
            matches += 1
        if matches != 1:
            raise ValueError(f"{where}: oneOf requires exactly one matching schema")
    kinds = rule.get("type")
    if kinds:
        test = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
                "string": lambda v: isinstance(v, str), "null": lambda v: v is None,
                "boolean": lambda v: isinstance(v, bool),
                "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
                "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)}
        if not any(test[k](value) for k in ([kinds] if isinstance(kinds, str) else kinds)):
            raise ValueError(f"{where}: wrong type")
    if "enum" in rule and value not in rule["enum"]:
        raise ValueError(f"{where}: value outside enum")
    if isinstance(value, dict):
        for name in rule.get("required", []):
            if name not in value:
                raise ValueError(f"{where}: missing {name}")
        for name, item in value.items():
            if name in (rule.get("properties") or {}):
                _validate_answer(item, rule["properties"][name], f"{where}.{name}")
            elif rule.get("additionalProperties") is False:
                raise ValueError(f"{where}: unexpected key {name}")
    if isinstance(value, list):
        if len(value) < rule.get("minItems", 0):
            raise ValueError(f"{where}: fewer than {rule['minItems']} items")
        for index, item in enumerate(value):
            _validate_answer(item, rule.get("items") or {}, f"{where}[{index}]")
    if isinstance(value, str) and "pattern" in rule and not re.search(rule["pattern"], value):
        raise ValueError(f"{where}: pattern mismatch")


def _read_first(prompt_text):
    read_first = set()
    collecting = False
    for line in prompt_text.splitlines():
        if re.match(r"^\s*(?:#+\s*)?(?:files to )?read first\s*:", line, flags=re.I):
            collecting = True
        elif collecting and not re.match(r"^\s*(?:[-*]|\d+[.)])\s+", line):
            collecting = False
        if collecting:
            read_first.update(p.rstrip(".,;:") for p in re.findall(r"(?:[.\w-]+/)+[.\w-]+", line))
    return read_first


def _folded(value):
    value = value.replace("\\", "/")
    drive = re.match(r"^/([A-Za-z])/(.*)", value)
    return (f"{drive.group(1)}:/{drive.group(2)}" if drive else value).lower()


def _outside_attempts(parts, root, extras):
    root = _folded(root).rstrip("/")
    staged = {_folded(p) for p in extras.split("|") if p}

    def escapes(token):
        absolute = re.match(r"^([A-Za-z]:)?[\\/]", token) is not None
        if not absolute and "/" not in token and "\\" not in token and ".." not in token:
            return False
        here = posixpath.normpath(_folded(token) if absolute else posixpath.join(root, _folded(token)))
        return not (here == root or here.startswith(root + "/") or here in staged or here == "/dev/null")

    attempts = []
    for part in parts:
        if part.get("type") != "tool":
            continue
        state = part.get("state") or {}
        given = state.get("input") or {}
        tool = str(part.get("tool", ""))
        targets = [given[k] for k in ("filePath", "file_path", "path", "workdir", "cwd") if isinstance(given.get(k), str)]
        if tool.lower() == "bash":
            targets += re.findall(r"[^\s\"'=;|&()<>]+", str(given.get("command", "")))
        attempts += [{"tool": tool, "target": t, "status": state.get("status")} for t in targets if escapes(t)]
    return attempts


def parse_core(raw_text, rc, schema_text=""):
    """The stream's answer and its schema verdict, shared by the result envelope and the rescue judge."""
    events = _events(raw_text)
    parts = [e.get("part") for e in events if isinstance(e.get("part"), dict)]
    texts = [p for p in parts if p.get("type") == "text" and isinstance(p.get("text"), str)]
    last = texts[-1].get("messageID") if texts else None
    answer = "\n".join(p["text"] for p in texts if p.get("messageID") == last).strip()
    errors = [e for e in events if e.get("type") == "error"]
    failed = rc != 0 or bool(errors) or not answer
    structured, schema_error = None, None
    if schema_text and not failed:
        fenced = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", answer, re.S)
        try:
            structured = json.loads(fenced.group(1) if fenced else answer)
            answer = json.dumps(structured, ensure_ascii=False)
            _validate_answer(structured, json.loads(schema_text))
        except (ValueError, OSError) as exc:
            failed, structured = True, None
            schema_error = str(exc)
            answer = f"Schema validation failed: {exc}\n{answer}"
    return {"events": events, "parts": parts, "answer": answer, "failed": failed,
            "structured": structured, "schema_error": schema_error, "errors": errors}


def parse_result(raw_text, rc, schema_text="", prompt_text="", attested_text="", attest_error="",
                 rate_limit_text="", root="", extras=""):
    """The CLI's event stream into the run envelope: the answer, the schema verdict, the error head
    and its HTTP status, the rate-limit file's verdict, engagement and outside-root attempts."""
    core = parse_core(raw_text, rc, schema_text)
    events, parts, answer, failed, structured = core["events"], core["parts"], core["answer"], core["failed"], core["structured"]
    errors = core["errors"]
    reads = set()
    for part in parts:
        if part.get("type") == "tool" and str(part.get("tool", "")).lower() == "read":
            args = (part.get("state") or {}).get("input") or {}
            path = args.get("filePath") or args.get("path") or ""
            if path:
                reads.add(path.replace("\\", "/"))
    read_first = _read_first(prompt_text) if prompt_text is not None else set()
    proven = read_first and all(any(r == p or r.endswith("/" + p) for r in reads) for p in read_first)
    attested = json.loads(attested_text) if attested_text else None
    usage = {}
    if attested:
        usage = {attested["model"]: {"canonicalModel": attested["model"], "inputTokens": attested["inputTokens"],
                                     "outputTokens": attested["outputTokens"],
                                     "cacheReadInputTokens": attested["cacheReadInputTokens"]}}
    result = {"type": "result", "subtype": "error" if failed else "success", "is_error": failed,
              "result": answer or raw_text[-1000:], "structured_output": structured, "modelUsage": usage,
              "engagement": "proven" if proven else "unproven", "rescues": [],
              "schema_error": core["schema_error"]}
    # The CLI's last error event is why the run failed: it leads the result, and its HTTP status rides
    # as `error_status`, the key the bench grid's rate-limit classifier reads.
    if errors:
        error = errors[-1].get("error") if isinstance(errors[-1].get("error"), dict) else {}
        data = error.get("data") if isinstance(error.get("data"), dict) else {}
        status = data.get("statusCode")
        head = " ".join(str(x) for x in (error.get("name") or "error", status) if x is not None)
        result["result"] = f"{head}: {data.get('message') or error.get('message') or ''}\n{result['result']}"
        if isinstance(status, int):
            result["error_status"] = status
    # A rate-limit log line is the same provider verdict as a 429 error event.
    limited = (rate_limit_text or "").strip()
    if limited:
        said = (re.search(r'error\.error="([^"]*)"', limited) or [None, limited])[1]
        kind = "RateLimitError" if "Rate limit exceeded" in said else "RetryError"
        result["result"] = f"{kind} 429: {said}\n{result['result']}"
        result["error_status"] = 429
    if root:
        result["outsideRootAttempts"] = _outside_attempts(parts, root, extras)
    if attest_error:
        result["result"] = attest_error + "\n" + result["result"]
    return result


def rescue_plan(core, rc, used, session):
    """The judge mode's decision: the rescue kind, its detail and the message to send, or empty when
    the run needs none. A kind already used never repeats; each kind has its own one-rescue budget.
    `core` is `parse_core`'s verdict, so the judge and the envelope read one answer."""
    steps = [p for p in core["parts"] if isinstance(p, dict) and p.get("type") == "step-finish"]
    answer, schema_error = core["answer"], core["schema_error"]
    kind = detail = message = ""
    if rc == 0 and session:
        if not answer and steps and (steps[-1].get("tokens") or {}).get("output") == 0 and "empty-turn" not in used:
            kind = "empty-turn"
            detail = f"last step_finish reason {steps[-1].get('reason')}, 0 output tokens, no text"
            message = "Continue the task from where you stopped; finish it and give the final answer.\n"
        elif schema_error is not None and "schema-repair" not in used:
            kind, detail = "schema-repair", schema_error
            message = ("Your final answer failed the JSON schema check: " + schema_error + "\n"
                       "Reply with only the corrected JSON object that matches the attached schema: "
                       "no markdown fence, no prose, no second object.\n")
    return kind, session, detail, message


def session_id(raw_text):
    for event in _events(raw_text):
        if event.get("sessionID"):
            return event["sessionID"]
    return ""


# ---------------------------------------------------------------- attestation

def attest(exported_text, upstream, agent, message_text, pairs):
    """What the export proves that the event stream cannot: the served model and agent on every turn,
    the stdin message verbatim, and each attached file whole against its launch snapshot."""
    data = json.loads(exported_text[exported_text.index("{"):])
    messages = data.get("messages") or []
    served = [m.get("info") or {} for m in messages if (m.get("info") or {}).get("role") == "assistant"]
    if not served:
        raise SeatError("export has no assistant turn to attest")
    for info in served:
        got = (info.get("providerID"), info.get("modelID"), info.get("agent") or info.get("mode"))
        if got[2] == "compaction":
            got = got[:2] + (agent,)
        if got != ("opencode", upstream, agent):
            raise SeatError(f"served identity {got!r} differs from requested (opencode, {upstream}, {agent})")
        if info.get("cost"):
            raise SeatError(f"export reports cost {info.get('cost')!r} on a free run")
    user = next((m for m in messages if (m.get("info") or {}).get("role") == "user"), {})

    def lf(value):
        return value.replace("\r\n", "\n")

    if not any(p.get("type") == "text" and lf(p.get("text") or "") == lf(message_text) for p in user.get("parts") or []):
        raise SeatError("the stdin message did not reach the model verbatim")
    reads = {}
    for part in user.get("parts") or []:
        body = part.get("text") or ""
        head = re.match(r"<path>(.*?)</path>", body)
        if part.get("type") == "text" and head:
            reads[head.group(1).replace("\\", "/").lower()] = body
    for path, snapshot in zip(pairs[::2], pairs[1::2]):
        body = reads.get(path.replace("\\", "/").lower())
        if body is None:
            raise SeatError(f"attached file never reached the model: {path}")
        lines = pathlib.Path(snapshot).read_text(encoding="utf-8").splitlines()
        whole = ("<content>\n" + "".join(f"{n}: {line}\n" for n, line in enumerate(lines, 1))
                 + f"\n(End of file - total {len(lines)} lines)\n</content>")
        if whole not in lf(body):
            raise SeatError(f"attached file reached the model incomplete: {path}")
    tokens = [info.get("tokens") or {} for info in served]
    return {"model": upstream,
            "inputTokens": sum(t.get("input") or 0 for t in tokens),
            "outputTokens": sum(t.get("output") or 0 for t in tokens),
            "cacheReadInputTokens": sum((t.get("cache") or {}).get("read") or 0 for t in tokens)}


def ensure_output(rc):
    return {"type": "result", "result": f"Launcher stopped before a CLI result (exit {rc}); see stderr.",
            "structured_output": None, "is_error": True}


# ---------------------------------------------------------------- the launcher's subcommands

def _shell_quote(value):
    if value == "":
        return "''"
    if re.fullmatch(r"[A-Za-z0-9_@%+=:,./-]+", value):
        return value
    return "'" + value.replace("'", "'\"'\"'") + "'"


def _assignments(pairs):
    return "\n".join(f"{name}={_shell_quote(str(value))}" for name, value in pairs)


def main(argv):
    command, args = argv[0], argv[1:]
    if command == "validate-flags":
        # validate-flags <valued> <switches> <token>... -> the record path, or a refusal on stdout exit 2
        record, refusal = validate_flags(args[2:], args[0], args[1])
        if refusal:
            print(refusal)
            return 2
        if record is not None:
            print("SC_RECORD=" + _shell_quote(record))
        return 0
    if command == "precheck":
        # precheck <shape> <base-builtins> <schema-file> <workdir> [context file...]
        shape, base, schema_file, workdir, *context = args
        refusal = precheck(shape, base, schema_file, workdir, context)
        if refusal:
            print(refusal)
            return 2
        return 0
    if command == "seat-policy":
        # seat-policy <shape> <resolved> <disallowed> <profiles-path>; the tool profile rides stdin.
        shape, resolved, disallowed, profiles_path = args[:4]
        profiles = json.loads(pathlib.Path(profiles_path).read_text(encoding="utf-8"))["kinds"]
        try:
            policy = seat_policy(shape, resolved, disallowed, json.load(sys.stdin), profiles)
        except SeatError as exc:
            print(str(exc))
            return 2
        print(_assignments([("OC_ALLOWED", policy["allowed"]), ("OC_AGENT", policy["agent"]),
                            ("SC_TOOL_PROFILE", json.dumps(policy["toolProfile"], indent=2))]))
        return 0
    if command == "permission-config":
        agent, allowed, root, extras, forbidden = (args + ["", "", "", "", ""])[:5]
        print(json.dumps(permission_config(agent, allowed, root, extras, forbidden)))
        return 0
    if command == "permission-gate":
        path, rc, allowed, root, extras, forbidden = (args + ["", "", "", "", "", ""])[:6]
        error = permission_gate_error(pathlib.Path(path).read_text(encoding="utf-8", errors="replace"),
                                      int(rc), allowed, root, extras, forbidden)
        if error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if command == "catalog":
        listing, upstream, effort, rc = args[:4]
        error = catalog_error(pathlib.Path(listing).read_text(encoding="utf-8", errors="replace"),
                              upstream, effort, int(rc))
        if error:
            print(error, file=sys.stderr)
            return 1
        return 0
    if command == "schema-check":
        error = schema_refusal(pathlib.Path(args[0]).read_text(encoding="utf-8"))
        if error:
            print(error, file=sys.stderr)
            return 2
        return 0
    if command == "read-cap":
        error = read_cap_refusal(pathlib.Path(args[0]).read_bytes())
        if error:
            print(error)
        return 0
    if command == "parse":
        import os
        env = os.environ
        raw = pathlib.Path(env["OC_RAW"]).read_text(encoding="utf-8", errors="replace")
        schema_text = pathlib.Path(env["OC_SCHEMA"]).read_text(encoding="utf-8") if env.get("OC_SCHEMA") else ""
        rescue_log = pathlib.Path(env["OC_RESCUE_LOG"]) if env.get("OC_RESCUE_LOG") else None
        rescue_lines = rescue_log.read_text(encoding="utf-8").splitlines() if rescue_log else []
        if env.get("OC_MODE") == "judge":
            used = {line.split("\t", 1)[0] for line in rescue_lines}
            rc = int(env["OC_RC"])
            kind, session, detail, message = rescue_plan(parse_core(raw, rc, schema_text), rc, used, session_id(raw))
            if kind:
                pathlib.Path(env["OC_RESCUE_MSG"]).write_text(message, encoding="utf-8", newline="\n")
            sys.stdout.buffer.write(("\x1f".join((kind, session, detail.replace("\n", " "))) + "\n").encode("utf-8"))
            return 0
        limit_path = pathlib.Path(env["OC_RATE_LIMIT"]) if env.get("OC_RATE_LIMIT") else None
        result = parse_result(
            raw, int(env["OC_RC"]), schema_text,
            pathlib.Path(env["OC_PROMPT"]).read_text(encoding="utf-8") if env.get("OC_PROMPT") else "",
            env.get("OC_ATTESTED") or "", env.get("OC_ATTEST_ERROR", ""),
            limit_path.read_text(encoding="utf-8", errors="replace") if limit_path and limit_path.is_file() else "",
            env.get("OC_ROOT", ""), env.get("OC_EXTRAS", ""))
        result["rescues"] = [{"kind": line.partition("\t")[0], "detail": line.partition("\t")[2]}
                             for line in rescue_lines]
        result.pop("schema_error", None)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    if command == "attest":
        exported, upstream, agent, message = args[:4]
        pairs = args[4:]
        try:
            usage = attest(pathlib.Path(exported).read_text(encoding="utf-8", errors="replace"), upstream, agent,
                           pathlib.Path(message).read_text(encoding="utf-8", newline=""), pairs)
        except SeatError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(json.dumps(usage))
        return 0
    if command == "ensure-output":
        print(json.dumps(ensure_output(args[0])))
        return 0
    if command == "session-id":
        print(session_id(pathlib.Path(args[0]).read_text(encoding="utf-8", errors="replace")))
        return 0
    print(f"unknown subcommand: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
