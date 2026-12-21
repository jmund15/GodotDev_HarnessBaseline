#!/usr/bin/env python3
"""The one resolver of a dispatched job's tool profile, and the one walk of the MCP registrations.

`guards/tool_profiles.json` is the sole defaults table: a job kind maps to its built-ins and its
logical MCP server names. Every consumer reads it here — `scripts/lib/sidecar_common.sh` for all
four launchers, `tools/sidecar_fanout.py` for forwarded deltas, `hooks/workflow_provider_guard.py`
for Workflow jobs — and none keeps a second copy of the defaults.

Logical names (`semantic-search`, `ai-worker`, `godot`) are resolved to the keys the active user,
project and plugin config registers (`ai-worker`, `plugin:semantic-search:semantic-search`),
because that is what `--mcp-config` and a launcher's strict config must name. An unresolvable
server is an error, not a warning: a strict config that quietly drops a server runs the job on an
inventory nobody chose.

A sidecar's MCP schemas reach its model by the route's own delivery, so `resolve-kind --transport` applies the
table's `transportMcp` policy for the transport's route: `defer` adds ToolSearch to the built-ins (the client
loads a schema when the child asks for it), `allowlist` denies every tool of a server in `mcpServerTools` that
the kind's `mcpTools` does not name (a proxied route keeps its schemas loaded until a probe shows a deferred tool
callable there; a server the job names with `+mcp:` keeps all its tools), and `dropServers` leaves a server out of the
default grant. With no transport, or a route the table names no policy for, the profile is the row's own.

A kind row's optional `plugin` names the plugin (`tools/adaptation.py` `plugins`) whose hook rows the kind's launch
needs: `sidecar_common.sh` refuses that launch while the plugin is unreadable.

A non-internal kind whose resolved built-ins lack Bash carries `gitInstructions: "off"`: it never commits or opens a
PR, so the launcher switches the client's commit-and-PR instructions off for it. An internal kind never carries it, for
the reason route policy skips it: an arm measures a tool frame.

`--tier` is the job's written tier: it replaces the shape or kind row's `tier` in the profile, which a sidecar
record archives as the run's role tier. An unknown tier refuses with the known list.

CLI:
  tool_profiles.py resolve-kind --kind K [--tools CSV] [--base-builtins CSV] [--config-dir D]
                           [--workdir W] [--tier T] [--transport T]
                           [--field profile|builtins|mcpServers|spec|mcpConfig|packed]
                           # `packed`: the profile, --tools, spec, --disallowedTools, gitInstructions and the strict MCP config, unit-separated, one read
  tool_profiles.py kind-row --kind K [--fields F,F]   # disclosure (default)|cacheTtl, unit-separated
  tool_profiles.py mcp-config <CSV or name list> [config-dir]   # --mcp-config's own builder
  tool_profiles.py table
  tool_profiles.py agents [--write] [--check] [--table P] [--agents-dir D]

`command-coverage` is retired and exits 2: its prose scan flagged commands that have no gap, and no judge
reads it now. `allowed-tools` pre-approves tools; it never bounds the actions inside them.

`agents` renders one `.claude/agents/<agentType>.md` per kind `agentType` and per `variants` entry: a generated
agent type carrying exactly that row's tools, so a Workflow engine can launch a delegate on the
kind's inventory. The files are generated from the table and never hand-edited. Without `--write`
the command exits 1 when a rendered file differs from disk; `--check` only suppresses the preview.
"""
import argparse
import json
import os
import re
import sys

import plugin_registry

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_REPO = os.path.dirname(_ROOT)
TABLE_PATH = os.path.join(_ROOT, "guards", "tool_profiles.json")
AGENTS_DIR = os.path.join(_ROOT, "agents")

MCP_PREFIX = "mcp:"
LEGACY_MCP_PREFIX = "mcp__"
MODES = ("shape-default", "delta", "legacy-replace", "task-base")
ENFORCEMENT = "strict"

# Orchestration built-ins an ordinary dispatch never gets (owner rule 2026-09-24). The CLI can grant
# them: `claude -p --tools Workflow,Agent,Read` lists Workflow and Task in its init event (2.1.281).
# A shape row that lists one carries it (the benchmark score driver's one Workflow call); no -t,
# delta or arm task row adds one.
RESERVED_BUILTINS = ("Workflow", "Agent")


def norm(name):
    """The registration key comparison form, shared with the config walk."""
    return re.sub(r"[^a-zA-Z0-9_-]", "_", name)


def load_table(path=None):
    """The parsed, validated defaults table. Raises ValueError on any structural defect."""
    with open(path or TABLE_PATH, encoding="utf-8") as handle:
        table = json.load(handle)
    for key in ("requiredReadTools", "canonicalOrder"):
        if not isinstance(table.get(key), list) or not table[key]:
            raise ValueError("table has no %s" % key)
    scoped = table.get("repoScopedServers", [])
    if not (isinstance(scoped, list) and all(isinstance(n, str) and n for n in scoped)):
        raise ValueError("repoScopedServers must be a list of server names")
    _validate_kinds(table.get("kinds"))
    _validate_variants(table.get("variants") or [], table["kinds"])
    _validate_transport_mcp(table)
    return table


KIND_ROUTES = ("launcher", "fanout", "engine", "agent")
TRANSPORT_MCP_MODES = ("defer", "allowlist")
DEFER_TOOL = "ToolSearch"
KIND_DISCLOSURES = ("bare", "pointer", "full")
CACHE_TTLS = ("5m", "1h")  # a sidecar child's prompt-cache lifetime (`CLAUDE_CODE_PROMPT_CACHE_TTL`); a row's `cacheTtl` default is 5m
# A kind whose row was deleted, mapped to the kind that replaced it. Its readers print the replacement
# instead of the unknown-kind list (`rules/harness_tooling.md` §Deleting a flag).
RETIRED_KINDS = {"lens": "scout"}


def kind_refusal(kind, unknown):
    """The error for a kind the table does not carry: a retired kind names its replacement, else `unknown`."""
    if kind in RETIRED_KINDS:
        return ValueError("kind %r is retired: use %r" % (kind, RETIRED_KINDS[kind]))
    return ValueError(unknown)


def _validate_kinds(kinds):
    if not isinstance(kinds, dict) or not kinds:
        raise ValueError("table has an empty kinds block")
    by_agent = {}
    for name, row in kinds.items():
        if not isinstance(row, dict):
            raise ValueError("kind %r is not an object" % name)
        builtins = row.get("builtins")
        if builtins is not None and not (isinstance(builtins, list) and builtins):
            raise ValueError("kind %r: builtins must be a non-empty list or null" % name)
        if not isinstance(row.get("mcpServers"), list):
            raise ValueError("kind %r: mcpServers must be a list" % name)
        plugin = row.get("plugin")
        if plugin is not None and not (isinstance(plugin, str) and plugin):
            raise ValueError("kind %r: plugin must be a non-empty plugin name or absent" % name)
        deny = row.get("denyTools", [])
        if not (isinstance(deny, list) and all(isinstance(t, str) and re.fullmatch(r"mcp__[\w-]+__[\w-]+", t) for t in deny)):
            raise ValueError("kind %r: denyTools must be a list of mcp__<server>__<tool> names" % name)
        if not isinstance(row.get("internal"), bool):
            raise ValueError("kind %r: internal must be a bool" % name)
        routes = row.get("routes")
        if not (isinstance(routes, list) and routes and all(r in KIND_ROUTES for r in routes)):
            raise ValueError("kind %r: routes must be a non-empty list of %s" % (name, "|".join(KIND_ROUTES)))
        if row.get("cacheTtl") not in (None,) + CACHE_TTLS:
            raise ValueError("kind %r: cacheTtl must be %s or absent" % (name, "|".join(CACHE_TTLS)))
        disclosure = row.get("disclosure")
        if disclosure is not None and disclosure not in KIND_DISCLOSURES:
            raise ValueError("kind %r: disclosure must be %s or null" % (name, "|".join(KIND_DISCLOSURES)))
        agent_type = row.get("agentType")
        if agent_type is not None and not (isinstance(agent_type, str)
                                           and re.fullmatch(r"[a-z][a-z0-9-]*", agent_type)):
            raise ValueError("kind %r: agentType must be a lowercase-hyphenated name" % name)
        if agent_type is not None and builtins is None:
            raise ValueError("kind %r: an agentType row needs its own built-ins" % name)
        if agent_type is not None:
            first = by_agent.setdefault(agent_type, name)
            if ((kinds[first]["builtins"], kinds[first]["mcpServers"], kinds[first].get("denyTools") or [])
                    != (builtins, row["mcpServers"], row.get("denyTools") or [])):
                raise ValueError("kinds %r and %r share agentType %r but carry different built-ins, "
                                 "mcpServers or denyTools: one agent file cannot serve both" % (first, name, agent_type))


def _validate_transport_mcp(table):
    """`mcpServerTools` (a server's full tool list), each kind's `mcpTools` allowlist over it, and `transportMcp`."""
    catalog = table.get("mcpServerTools", {})
    if not (isinstance(catalog, dict) and all(isinstance(v, list) and v and all(isinstance(t, str) for t in v)
                                              for v in catalog.values())):
        raise ValueError("mcpServerTools must map a server name to its non-empty tool list")
    for name, row in table["kinds"].items():
        allow = row.get("mcpTools", {})
        if not isinstance(allow, dict):
            raise ValueError("kind %r: mcpTools must map a server name to its allowed tools" % name)
        for server, tools in allow.items():
            if server not in row["mcpServers"] or server not in catalog:
                raise ValueError("kind %r: mcpTools names %r, which the kind does not hold or mcpServerTools does "
                                 "not list" % (name, server))
            named = isinstance(tools, list) and bool(tools) and all(isinstance(t, str) for t in tools)
            unknown = sorted(set(tools) - set(catalog[server])) if named else []
            if not named or unknown:
                raise ValueError("kind %r: mcpTools.%s must be a non-empty list of tools of that server%s"
                                 % (name, server, " (unknown: %s)" % ", ".join(unknown) if unknown else ""))
    policy = table.get("transportMcp", {})
    if not isinstance(policy, dict):
        raise ValueError("transportMcp must map a route to its policy")
    for route, row in policy.items():
        drop = row.get("dropServers", []) if isinstance(row, dict) else None
        if not (isinstance(row, dict) and row.get("mcp") in TRANSPORT_MCP_MODES
                and isinstance(drop, list) and all(isinstance(s, str) for s in drop)):
            raise ValueError("transportMcp.%s needs mcp: %s and an optional dropServers list"
                             % (route, "|".join(TRANSPORT_MCP_MODES)))


def _validate_variants(variants, kinds):
    """A variant is a public kind plus a signed built-in delta, rendered as its own agent file so a native
    job (`agent()` has no `tools` option) can run on it. `Edit`/`Write` belong to `author` alone."""
    if not isinstance(variants, list):
        raise ValueError("table variants must be a list")
    taken = {row.get("agentType") for row in kinds.values() if row.get("agentType")}
    for variant in variants:
        kind = variant.get("kind") if isinstance(variant, dict) else None
        if kind not in kinds or kinds[kind]["internal"] or not kinds[kind].get("agentType"):
            raise ValueError("variant %r: kind must be a public kind with an agentType" % (variant,))
        agent_type = variant.get("agentType")
        if not (isinstance(agent_type, str) and re.fullmatch(r"[a-z][a-z0-9-]*", agent_type)):
            raise ValueError("variant %r: agentType must be a lowercase-hyphenated name" % (variant,))
        if agent_type in taken:
            raise ValueError("variant %r: agentType %r is already taken by a kind or another variant"
                             % (variant, agent_type))
        taken.add(agent_type)
        add, remove = variant.get("add") or [], variant.get("remove") or []
        if not (add or remove) or not all(isinstance(i, str) and i for i in add + remove):
            raise ValueError("variant %r: add/remove must hold built-in names, at least one" % (variant,))
        writes = [a for a in add if a in ("Edit", "Write")]
        if writes and kind != "author":
            raise ValueError("variant %r: %s on kind %r: a job that writes is an author"
                             % (variant, ", ".join(writes), kind))
        if any(i in RESERVED_BUILTINS for i in add):
            raise ValueError("variant %r: orchestration built-ins stay with the calling session" % (variant,))


def public_kinds(table=None):
    """The kinds a job may name, read from the table (rows with `internal: false`), in table order."""
    table = table or load_table()
    return [name for name, row in (table.get("kinds") or {}).items() if not row["internal"]]


def split_csv(value):
    """The non-empty, trimmed entries of a CSV. `""` gives []."""
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def parse_tools_csv(csv):
    """(mode, add, remove) for a `-t` value.

    `""` is `shape-default`: the caller asserted nothing, so the shape's own row applies. A CSV
    where every entry carries a sign is a `delta`. A CSV with no signs is the old absolute
    `--allowedTools` list, kept for old callers as `legacy-replace`. Mixing the two grammars in
    one CSV is the ambiguous input the caller has to resolve, so it raises.
    """
    entries = split_csv(csv)
    if not entries:
        return "shape-default", [], []
    signed = [e.startswith("+") or e.startswith("-") for e in entries]
    if all(signed):
        add = [e[1:].strip() for e in entries if e.startswith("+")]
        remove = [e[1:].strip() for e in entries if e.startswith("-")]
        return "delta", add, remove
    if any(signed):
        raise ValueError("mixed signed and unsigned -t: %s. Use all-signed for a delta "
                         "(+Bash,-Grep,+mcp:godot) or all-unsigned for a legacy replacement." % csv)
    return "legacy-replace", [], []


def tools_delta(raw):
    """Signed string/list or structured add/remove for a Workflow or fan-out job.

    Only launcher `-t` has the legacy absolute-list grammar. An explicit job `tools` value that
    cannot be read as a delta is an error, never an empty profile.
    """
    if raw is None:
        return [], []
    if isinstance(raw, (str, list)):
        if isinstance(raw, list) and not all(isinstance(item, str) for item in raw):
            raise ValueError("tools list needs signed strings such as ['+Bash', '-Grep']")
        entries = split_csv(raw if isinstance(raw, str) else ",".join(raw))
        if not entries or any(item[0] not in "+-" or not item[1:].strip() for item in entries):
            raise ValueError("tools needs a signed delta such as '+Bash,-Grep'; an unsigned list is not a Workflow grant")
        return ([item[1:].strip() for item in entries if item[0] == "+"],
                [item[1:].strip() for item in entries if item[0] == "-"])
    if not isinstance(raw, dict) or not set(raw) <= {"add", "remove", "base"}:
        raise ValueError("tools needs a signed string/list or structured {add: [...], remove: [...], base?: [...]} delta")
    out = []
    for key in ("add", "remove"):
        value = raw.get(key, [])
        if isinstance(value, str):
            value = split_csv(value)
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise ValueError("tools.%s needs a list or CSV of built-in names" % key)
        entries = [item.strip() for item in value]
        if any(not item or item.startswith(("+", "-")) for item in entries):
            raise ValueError("tools.%s needs bare names; use signs only in a string/list delta" % key)
        out.append(entries)
    return out[0], out[1]


def signed_csv(add, remove):
    """The `-t` a delta becomes on the command line: `+Bash,-mcp:ai-worker`."""
    return ",".join(["+%s" % a for a in (add or [])] + ["-%s" % r for r in (remove or [])])


def _builtin_entries(values):
    return [v for v in values if not v.startswith(MCP_PREFIX)]


def _server_entries(values):
    return [v[len(MCP_PREFIX):] for v in values if v.startswith(MCP_PREFIX)]


def _canonical(items, order):
    """`items` de-duplicated, in the table's canonical order, then any unknown name in input order."""
    seen, known, unknown = set(), [], []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        (known if item in order else unknown).append(item)
    return sorted(known, key=order.index) + unknown


def _legacy_spec(csv):
    """(builtins, servers) for a legacy absolute CSV: the old `-t` grammar, unchanged.

    Built-in names keep their written order and a rule specifier reduces to its tool, exactly as
    `sc_builtin_tools` reduces it; `mcp__<server>` entries name a server.
    """
    builtins, servers = [], []
    for entry in split_csv(csv):
        token = entry.split("(", 1)[0].strip()
        if not token:
            continue
        if token.startswith(LEGACY_MCP_PREFIX) and len(token) > len(LEGACY_MCP_PREFIX):
            name = token[len(LEGACY_MCP_PREFIX):].split("__", 1)[0]
            if name not in servers:
                servers.append(name)
        elif token not in builtins:
            builtins.append(token)
    return builtins, servers


# ------------------------------------------------------------------- MCP registrations

def project_config_dir(wd):
    """The directory whose `.mcp.json` is `wd`'s project config: the nearest one from `wd` up to its
    git toplevel. A `wd` in no git repo reads only its own, so a stray file above it is never adopted."""
    wd = os.path.abspath(wd)
    chain, cur = [], wd
    while True:
        chain.append(cur)
        if os.path.exists(os.path.join(cur, ".git")):
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            return wd
        cur = parent
    return next((d for d in chain if os.path.isfile(os.path.join(d, ".mcp.json"))), cur)


def load_registrations(config_dir="", workdir="", plugin_root=None):
    """[(registered key, server config)] in precedence order: project > .mcp.json > user > plugin.

    The one walk of the config scopes. `sc_mcp_config` and the resolver both read it, so a server
    name resolves the same way whether a launcher is building `--mcp-config` or validating a
    profile before spend.
    """
    cfg = config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or ""
    wd = workdir or os.environ.get("SC_WORKDIR") or _REPO
    home = cfg or os.path.expanduser("~")

    def load(path):
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}

    def same(a, b):
        return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))

    state = load(os.path.join(home, ".claude.json"))
    candidates = []
    for project, values in (state.get("projects") or {}).items():
        if same(project, wd):
            candidates += list((values.get("mcpServers") or {}).items())
    project_dir = project_config_dir(wd)
    project_conf = load(os.path.join(project_dir, ".mcp.json")).get("mcpServers") or {}
    # `CLAUDE_PROJECT_DIR` is the directory the file was read from, which for a subdirectory of a
    # repo is the repo root, not the workdir.
    candidates += [(k, _expand_env(v, project_dir)) for k, v in project_conf.items()]
    candidates += list((state.get("mcpServers") or {}).items())
    plugins_dir = (os.path.join(cfg, "plugins") if cfg
                   else os.path.join(home, ".claude", "plugins"))
    try:
        installed = plugin_registry.read(os.path.join(plugins_dir, "installed_plugins.json")).get("plugins") or {}
    except (OSError, ValueError):
        installed = {}
    for key, entries in installed.items():
        entry = next((e for e in entries if e.get("scope") in ("project", "local")
                      and same(e.get("projectPath"), wd)), None) \
            or next((e for e in entries if e.get("scope") == "user"), None)
        root = (entry or {}).get("installPath")
        if not root:
            continue
        decl = load(os.path.join(root, ".claude-plugin", "plugin.json")).get("mcpServers")
        if isinstance(decl, str):
            decl = load(os.path.join(root, decl)).get("mcpServers")
        if not isinstance(decl, dict):
            decl = load(os.path.join(root, ".mcp.json")).get("mcpServers") or {}
        root_fwd = root.replace("\\", "/")
        for name, conf in decl.items():
            conf = json.loads(json.dumps(conf).replace(
                "${CLAUDE_PLUGIN_ROOT}", root_fwd.replace('"', '\\"')))
            candidates.append(("plugin:%s:%s" % (key.split("@", 1)[0], name), conf))
    if plugin_root is not None:
        plugin_root.extend(candidates)
    seen, out = set(), []
    for key, conf in candidates:
        if norm(key) in seen:
            continue
        seen.add(norm(key))
        out.append((key, _expand_env(conf, wd)))
    return out


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

# Claude Code sets this variable in a SPAWNED server's env, never in its own, so a walk that left
# `${CLAUDE_PROJECT_DIR:-.}` to `os.environ` would hand the child `.` — relative to the CHILD's
# working directory, not the repository.
_PROJECT_DIR_VAR = "CLAUDE_PROJECT_DIR"


def _expand_env(value, base=""):
    """`${VAR}` and `${VAR:-default}` expanded as Claude Code expands `.mcp.json`; an unset VAR
    with no default stays literal, so the child reports the missing variable by name.

    `base` is the directory the config was read from. For a spawned child, `CLAUDE_PROJECT_DIR` is
    a fact about the walk rather than about this process's environment, so `base` supplies it, as
    an absolute path, and wins over a planted `os.environ` value. A caller that passes no base
    keeps the environment's value and the written default; every pre-existing caller is unchanged.
    """
    project = os.path.abspath(base) if base else None

    def expand(item):
        if isinstance(item, dict):
            return {k: expand(v) for k, v in item.items()}
        if isinstance(item, list):
            return [expand(v) for v in item]
        if not isinstance(item, str):
            return item

        def sub(m):
            name, default = m.group(1), m.group(2)
            if project is not None and name == _PROJECT_DIR_VAR:
                return project
            env = os.environ.get(name)
            if env is not None:
                return env
            return default if default is not None else m.group(0)

        return _ENV_REF.sub(sub, item)

    return expand(value)


def registered_key(logical, candidates):
    """The registered key a logical server name resolves to, or None.

    A logical name matches its own registered key (`ai-worker`) or the tail of a plugin-qualified
    one (`semantic-search` -> `plugin:semantic-search:semantic-search`). First match in precedence
    order wins.
    """
    want = norm(logical)
    for key, _conf in candidates:
        seg = norm(key)
        if seg == want or seg.endswith("_" + want):
            return key
    return None


def resolve_servers(logical_names, candidates, registered=None):
    """(registered keys, {logical: registered}) or ValueError naming every unresolvable name."""
    keys, mapping, missing = [], {}, []
    for name in logical_names:
        key = registered_key(name, candidates)
        if key is None:
            missing.append(name)
            continue
        mapping[name] = key
        if key not in keys:
            keys.append(key)
    if missing:
        have = ", ".join(sorted(k for k, _ in candidates)) or "none"
        raise ValueError("MCP server(s) not registered in this config: %s (registered: %s). "
                         "A requested server the config does not define is an error, not a "
                         "server silently dropped." % (", ".join(missing), have))
    if registered is not None:
        registered.update(mapping)
    return keys, mapping


def strict_mcp_config(keys, candidates):
    """`{"mcpServers": {...}}` holding exactly `keys`, in the order given."""
    by_key = dict(candidates)
    return {"mcpServers": {k: by_key[k] for k in keys if k in by_key}}


# ------------------------------------------------------------------- resolution

def resolve(kind, tools_csv="", add=(), remove=(), base_builtins=None,
            candidates=None, table=None, registered=None, walk_mcp=True, tier=None):
    """The resolved profile of one job over a `kinds` row, with no route check. Launchers, the fan-out
    and the native hooks resolve through `resolve_kind`, which adds the route and write checks; this one
    serves the callers that name a kind directly (`lens_briefs.py`, the score daemon, proofs).

    `tier` is the job's written tier: it replaces the shape row's `tier` in the profile, canonicalized
    (`validation` folds onto `fanout`); an unknown one raises `model_registry.RegistryError`.

    `tools_csv` is the `-t` value as written; `add`/`remove` carry a caller's structured delta
    (`tools.add`/`tools.remove` in a jobs file) and are merged with whatever `-t` named. Every
    item is a canonical built-in name or `mcp:<logical-server>`. `walk_mcp=False` resolves the
    built-ins only, leaving `mcpRegistrations` empty, for a planner whose launcher walks the config.
    """
    table = table or load_table()
    kinds = table["kinds"]
    if kind not in kinds:
        raise kind_refusal(kind, "unknown kind %r (legal: %s)" % (kind, ", ".join(sorted(kinds))))
    return _resolve_row(kind, kinds[kind], tools_csv, add, remove, base_builtins, candidates, table,
                        registered, walk_mcp, tier)


def transport_policy(transport, table=None):
    """The table's MCP policy for a sidecar transport's route: `{}` when no transport is named or the route has
    none, `{"mcp": "defer"|"allowlist", "dropServers": [...]}` otherwise. A transport the registry does not know
    raises, so a launcher on an unregistered one refuses rather than loading every schema."""
    if not transport:
        return {}
    import model_registry
    data = model_registry.load()
    if transport not in (data.get("transports") or {}):
        raise ValueError("unknown transport %r: the registry names %s"
                         % (transport, ", ".join(sorted(data.get("transports") or {}))))
    table = table or load_table()
    return (table.get("transportMcp") or {}).get(model_registry.route_of(transport, data)) or {}


def _withheld_tools(servers, row, table):
    """`mcp__<server>__<tool>` for every tool of a server the kind holds but its `mcpTools` allowlist omits."""
    catalog = table.get("mcpServerTools") or {}
    allow = row.get("mcpTools") or {}
    return ["%s%s__%s" % (LEGACY_MCP_PREFIX, server, tool) for server in servers if server in allow
            for tool in catalog.get(server, []) if tool not in allow[server]]


def _resolve_row(kind, row, tools_csv, add, remove, base_builtins, candidates, table, registered, walk_mcp,
                 tier=None, transport=None):
    """`resolve` over one `kinds` row named `kind`. `transport` applies that route's MCP policy (`transport_policy`),
    except to an internal kind: a benchmark arm and its review seat measure a tool frame, and a route policy would
    change what they measure."""
    policy = transport_policy(transport, table)
    if row.get("internal"):
        policy = {}
    default_builtins = row["builtins"]
    default_servers = list(row["mcpServers"])

    mode, csv_add, csv_remove = parse_tools_csv(tools_csv)
    add = [a.strip() for a in add if a and a.strip()]
    remove = [r.strip() for r in remove if r and r.strip()]

    # `arm`'s row carries no built-ins: its task row supplies them. The unsigned `-t` a benchmark
    # cell passes IS that task row, so it becomes the base rather than a legacy replacement of a
    # base that does not exist.
    task_base = kind == "arm"
    if task_base and mode == "legacy-replace":
        mode = "task-base"
    if task_base and mode == "task-base":
        base_builtins = _legacy_spec(tools_csv)[0]
    if task_base and base_builtins is None:
        raise ValueError("kind 'arm' needs its task's built-in list before resolution: pass "
                         "-t <csv> or --base-builtins")
    add = csv_add + add
    remove = csv_remove + remove
    if mode in ("legacy-replace", "task-base") and (add or remove):
        raise ValueError("a %s -t is absolute: it cannot be combined with a tools.add/tools.remove "
                         "delta. Use the signed grammar (+Bash,-Grep,+mcp:godot)." % mode)

    for item in add + remove:
        if item.startswith(MCP_PREFIX):
            if len(item) == len(MCP_PREFIX):
                raise ValueError("empty MCP server name in %r" % item)
        elif not item:
            raise ValueError("empty tool name")
    both = sorted(set(add) & set(remove))
    if both:
        raise ValueError("named in both add and remove: %s" % ", ".join(both))
    dupes = sorted({i for i in add + remove if (add + remove).count(i) > 1})
    if dupes:
        raise ValueError("repeated item(s): %s" % ", ".join(dupes))

    add_builtins, add_servers = _builtin_entries(add), _server_entries(add)
    rm_builtins, rm_servers = _builtin_entries(remove), _server_entries(remove)

    if mode in ("legacy-replace", "task-base"):
        builtins, servers = _legacy_spec(tools_csv)
        if mode == "task-base":
            servers = list(default_servers)   # the row still owns MCP; the task row owns built-ins
    elif default_builtins is not None:
        builtins, servers = list(default_builtins), list(default_servers)
    else:
        builtins, servers = list(base_builtins), list(default_servers)

    # A removal ADDS nothing to a profile: it is a correction to that shape's own row, so it must
    # name something the row already carries (the task row, for an arm's built-ins).
    row_builtins = builtins if mode == "task-base" else (default_builtins or [])
    missing = [b for b in rm_builtins if b not in row_builtins]
    missing += ["mcp:" + s for s in rm_servers if s not in default_servers]
    if missing:
        raise ValueError("cannot remove what the shape does not carry: %s (shape row: %s)"
                         % (", ".join(sorted(missing)),
                            ", ".join(list(row_builtins) + ["mcp:" + s for s in default_servers])
                            or "nothing"))
    if mode != "task-base":
        builtins = [b for b in builtins if b not in rm_builtins]
    builtins = _canonical(builtins + add_builtins, table["canonicalOrder"])
    row_owned = default_builtins if mode in ("shape-default", "delta") else []
    ungrantable = [b for b in builtins if b in RESERVED_BUILTINS and b not in (row_owned or [])]
    if ungrantable:
        raise ValueError(
            "cannot grant %s to a dispatch: orchestration built-ins (%s) stay with the calling "
            "session. Only a shape row that lists one carries it (bench-score). Drop it, or "
            "dispatch that job natively."
            % (", ".join(ungrantable), ", ".join(RESERVED_BUILTINS)))
    servers = [s for s in servers if s not in rm_servers]
    for s in add_servers:
        if s not in servers:
            servers.append(s)
    dropped = [s for s in policy.get("dropServers", []) if s in servers]
    asked = [s for s in dropped if s in add_servers]
    if asked:
        raise ValueError("%s is not granted on the %s route: guards/tool_profiles.json transportMcp withholds it "
                         "there. Drop %s from -t."
                         % (", ".join("mcp:" + s for s in asked), transport, ", ".join("+mcp:" + s for s in asked)))
    servers = [s for s in servers if s not in dropped]
    deferred = policy.get("mcp") == "defer" and bool(servers)
    if deferred:
        builtins = _canonical(builtins + [DEFER_TOOL], table["canonicalOrder"])

    if not builtins:
        raise ValueError("resolved built-ins are empty: the child could not read its brief")
    required = [b for b in table["requiredReadTools"] if b in builtins]
    if not required:
        raise ValueError("resolved built-ins keep none of %s: the child could not read its brief"
                         % ", ".join(table["requiredReadTools"]))

    if not walk_mcp:
        keys, mapping = [], {}
    else:
        if candidates is None:
            candidates = load_registrations()
        # A repo-scoped server (the table's `repoScopedServers`) that the row supplies by default and
        # the workdir's repo does not register is left out, not refused: the workdir is outside the
        # repo (a benchmark arm root, which must not read the repo). A requested one still refuses.
        if mode in ("shape-default", "delta", "task-base"):
            left = [s for s in default_servers if s in table.get("repoScopedServers", [])
                    and s not in add_servers and s in servers and registered_key(s, candidates) is None]
            if left:
                servers = [s for s in servers if s not in left]
                print("[sidecar] left out %s from the default profile: no git repo at the workdir registers it"
                      % ", ".join("mcp:" + s for s in left), file=sys.stderr)
        keys, mapping = resolve_servers(servers, candidates, registered=registered)

    profile = {
        "kind": kind,
        "builtins": builtins,
        "mcpServers": servers,
        "add": list(add),
        "remove": list(remove),
        "overrideMode": mode,
        "enforcement": ENFORCEMENT,
        "mcpRegistrations": mapping,
        "denyTools": list(row.get("denyTools") or []),
    }
    if policy.get("mcp") == "allowlist":
        # A server the job named with `+mcp:` is the dispatcher's own grant: its allowlist lifts for this job.
        narrowed = [s for s in servers if s not in add_servers]
        profile["denyTools"] += [t for t in _withheld_tools(narrowed, row, table) if t not in profile["denyTools"]]
    if deferred:
        profile["mcpDelivery"] = "deferred"
    if not row.get("internal") and "Bash" not in builtins:
        profile["gitInstructions"] = "off"
    if row.get("agentType"):
        profile["agentType"] = row["agentType"]
    if tier:
        import model_registry
        profile["tier"] = model_registry.canonical_tier(tier)
    elif row.get("tier"):
        profile["tier"] = row["tier"]
    return profile, tool_spec(profile, keys), keys


def resolve_kind(kind, add=(), remove=(), *, route, table=None, base_builtins=None, candidates=None,
                 registered=None, walk_mcp=True, tools_csv="", tier=None, transport=None):
    """The resolved profile of one job by its `kind` row: built-ins, MCP servers, disclosure, guard,
    agentType and tier. `tier` is the job's written tier: it replaces the row's, canonicalized
    (`validation` folds onto `fanout`); an unknown one raises `model_registry.RegistryError`. `route` is the caller's route (launcher|fanout|engine|agent); an internal kind
    is open only to the routes its row lists. An unsigned `tools_csv` (the retired absolute `-t` list)
    and `base_builtins` are legal only on the internal `arm` kind, whose row carries its task's built-ins.
    `transport` is the sidecar's paying transport: its route's MCP policy applies (`transport_policy`)."""
    table = table or load_table()
    kinds = table.get("kinds") or {}
    public = public_kinds(table)
    if kind not in kinds:
        raise kind_refusal(kind, "unknown kind %r: a job names one of: %s" % (kind, ", ".join(public)))
    row = kinds[kind]
    if route not in row["routes"]:
        raise ValueError("kind %r is internal to %s; a %s job names one of: %s"
                         % (kind, ", ".join(row["routes"]), route, ", ".join(public)))
    if kind != "arm":
        if parse_tools_csv(tools_csv)[0] == "legacy-replace":
            raise ValueError("-t %s is an absolute tool list, which a kind does not take: pass -G <kind> "
                             "(%s) and a signed delta (-t +mcp:godot or -t -mcp:ai-worker)"
                             % (tools_csv, ", ".join(public)))
        if base_builtins is not None and route == "launcher":
            raise ValueError("-B is the task row of -G arm, not a flag of -G %s" % kind)
    profile, _spec, keys = _resolve_row(kind, row, tools_csv, add, remove, base_builtins, candidates, table,
                                        registered, walk_mcp, transport=transport)
    writes = [a for a in profile["add"] if a in ("Edit", "Write")]
    if writes and not row.get("writes"):
        raise ValueError("%s on kind %r: a job that writes is an author: use kind author"
                         % (", ".join(writes), kind))
    profile["disclosure"] = row.get("disclosure")
    profile["guard"] = row.get("guard")
    for key in ("agentType", "tier"):
        if row.get(key):
            profile[key] = row[key]
        else:
            profile.pop(key, None)
    if tier:
        import model_registry
        profile["tier"] = model_registry.canonical_tier(tier)
    return profile, tool_spec(profile, keys), keys


OPERATION_KEYS = ("runs", "writes")


def declared_operations(job):
    """`(runs, writes)` a jobs-file entry declares, or None when it carries neither key. One key alone declares the
    other empty. Raises ValueError when a present key is not a list of non-empty strings."""
    if not isinstance(job, dict) or not any(key in job for key in OPERATION_KEYS):
        return None
    out = []
    for key in OPERATION_KEYS:
        value = job.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
            raise ValueError("`%s` must be a list of non-empty strings (%s), got %r"
                             % (key, "a shell command, or mcp:<server>[/<tool>]" if key == "runs"
                                else "the paths the job writes", value))
        out.append([item.strip() for item in value])
    return tuple(out)


# A `runs` entry of the form `/<name> [args]` is a slash command the job runs, never a shell command.
_SLASH_RUN = re.compile(r"^/(?P<name>[A-Za-z0-9_]+)(?:\s|$)")


def operations_refusal(profile, runs, writes, root=None):
    """Why a job whose tools are `profile` (a resolved kind: `kind`, `builtins`, `mcpServers`, `denyTools`) cannot do
    what it declares, else None. A `writes` path needs Edit or Write. A `runs` entry `mcp:<server>` needs that server
    and `mcp:<server>/<tool>` also needs the tool outside `denyTools`; `/<name>` is a slash command and needs every
    built-in its `allowed-tools` line grants (`command_grants`), which no kind holds when the grant is Workflow or
    Agent, so a delegate never runs a fan-out command; any other `runs` entry is a shell command and needs Bash.
    `root` is the checkout whose `.claude/commands` define a `/<name>`, else this checkout's. The entries are matched
    by those forms only: a command's text is never read for its meaning."""
    builtins = set(profile.get("builtins") or [])
    servers = set(profile.get("mcpServers") or [])
    denied = set(profile.get("denyTools") or [])
    gaps, fixes = [], []
    if writes and not builtins & {"Edit", "Write"}:
        gaps.append("it writes %s, which needs Edit or Write" % ", ".join(writes[:3]))
        fixes.append("a job that writes is kind author")
    slash = {}
    commands = []
    for entry in runs:
        found = _SLASH_RUN.match(entry)
        if found:
            slash.setdefault(found.group("name"), entry)
        elif not entry.startswith(MCP_PREFIX):
            commands.append(entry)
    if commands and "Bash" not in builtins:
        gaps.append("it runs `%s`, which needs Bash" % commands[0])
        fixes.append("pick a kind and row that hold Bash")
    for name in slash:
        if not os.path.isfile(os.path.join(_commands_dir(root), name + ".md")):
            gaps.append("it runs /%s, which no command file defines" % name)
            fixes.append("name an existing command in `runs`")
            continue
        carried = _profile_builtins()
        lacking = [g for g in command_grants(name, root) if g in carried and g not in builtins]
        if not lacking:
            continue
        gaps.append("it runs /%s, whose allowed-tools grant %s" % (name, ", ".join(lacking)))
        if any(g in RESERVED_BUILTINS for g in lacking):
            fixes.append("a delegate holds no Workflow or Agent, so the orchestrator runs /%s itself and dispatches "
                         "its lenses (orchestration §0)" % name)
        else:
            fixes.append("pick a kind that holds %s" % ", ".join(lacking))
    for entry in runs:
        if not entry.startswith(MCP_PREFIX):
            continue
        server, _sep, tool = entry[len(MCP_PREFIX):].partition("/")
        if server not in servers:
            gaps.append("it runs %s, which needs the `%s` MCP server" % (entry, server))
            fixes.append("add `+mcp:%s` to `tools` or pick a kind that holds it" % server)
        elif tool and "%s%s__%s" % (LEGACY_MCP_PREFIX, server, tool) in denied:
            gaps.append("it runs %s, which kind %r denies" % (entry, profile.get("kind")))
            fixes.append("pick a kind that holds it")
    if not gaps:
        return None
    return ("kind %r lacks a tool the job declares: %s. Fix: %s (reference/sidecar_dispatch.md §Job kind)."
            % (profile.get("kind"), "; ".join(gaps), "; ".join(dict.fromkeys(fixes))))


def native_agent_type(profile, table=None):
    """The generated agent type a native job runs as: its kind row's `agentType` when it carries no
    delta, else the `variants` entry (`{"kind", "add", "remove", "agentType"}`) naming exactly its delta.
    Raises ValueError when no agent file covers it: `agent()` has no `tools` option, so a delta with no
    file would run on the kind's tools, not the job's."""
    table = table or load_table()
    held = set(((table.get("kinds") or {}).get(profile.get("kind")) or {}).get("builtins") or [])
    add, remove = sorted(set(profile.get("add") or []) - held), sorted(profile.get("remove") or [])   # a grant the row holds changes nothing
    if not add and not remove:
        if not profile.get("agentType"):
            raise ValueError("kind %r names no agentType: a native job cannot run on it" % profile.get("kind"))
        return profile["agentType"]
    for variant in table.get("variants") or []:
        if (variant.get("kind") == profile.get("kind") and sorted(variant.get("add") or []) == add
                and sorted(variant.get("remove") or []) == remove and variant.get("agentType")):
            return variant["agentType"]
    raise ValueError("kind %r with %s has no covering agent file: `agent()` takes no tools option, so a "
                     "native job runs only as a generated agent type. Drop the delta, or add a `variants` "
                     "entry for it to guards/tool_profiles.json and render it with `tool_profiles.py agents --write`"
                     % (profile.get("kind"), " ".join(["+%s" % a for a in add] + ["-%s" % r for r in remove])))


def kind_guard(kind, table=None):
    """The guard file set a kind's row names (`survey`, `review`, `author`, `common`, `arm`), else the kind
    itself (`bench-score` has no row guard). None for an unknown kind."""
    row = (table or load_table())["kinds"].get(kind)
    return None if row is None else (row.get("guard") or kind)


def engine_job(kind, table=None):
    """The `dispatch.js` job fields a kind translates to: the kind itself, which the engine runs as its row's
    generated agent type. Only a kind that lists the `engine` route translates; any other job stays a sidecar."""
    table = table or load_table()
    row = (table.get("kinds") or {}).get(kind)
    if row is None:
        raise kind_refusal(kind, "unknown kind %r: a job names one of: %s"
                           % (kind, ", ".join(public_kinds(table))))
    if "engine" not in row["routes"]:
        raise ValueError("kind %r does not list the engine route: its job stays a sidecar" % kind)
    return {"kind": kind}


def tool_spec(profile, keys):
    """The `-t`-grammar spec for a resolved profile: built-ins, then `mcp__<server>` per key.

    Keys are normalized (`plugin:semantic-search:semantic-search` ->
    `plugin_semantic-search_semantic-search`), which is both the form `--allowedTools` takes as a
    server-level entry and the form `sc_mcp_config` resolves back to the registration.
    """
    return ",".join(list(profile["builtins"]) + [LEGACY_MCP_PREFIX + norm(k) for k in keys])


# ------------------------------------------------------------------- slash commands and fan-out
# A command's `allowed-tools` frontmatter line is the one home of what running it needs, and the
# fan-out set derives from it: a grant of Workflow or Agent (`Task` is Agent's older name) makes a
# command a fan-out, which no delegate profile carries (orchestration §0). A job's declared `runs`
# entry `/<name>` is checked against `command_grants` (`operations_refusal`): the launch decision, which
# reads no prose.
_GRANT_ALIASES = {"Task": "Agent"}


def _profile_builtins():
    """The built-ins a profile can carry or refuse. A grant outside them (Skill, Monitor,
    SlashCommand) is nothing a shape or delta could supply, so it is never a brief requirement."""
    return set(load_table()["canonicalOrder"]) | set(RESERVED_BUILTINS)


def _commands_dir(root=None):
    """`<root>/.claude/commands`, or this checkout's when `root` has none: a sidecar workdir
    outside a checkout still runs this harness's commands."""
    if root:
        path = os.path.join(root, ".claude", "commands")
        if os.path.isdir(path):
            return path
    return os.path.join(_REPO, ".claude", "commands")


def _split_grants(value):
    """`Bash(git diff:*), Read` -> ["Bash(git diff:*)", "Read"]: commas inside parentheses stay."""
    out, depth, current = [], 0, ""
    for ch in value:
        if ch == "," and depth == 0:
            out.append(current.strip())
            current = ""
            continue
        depth += (ch == "(") - (ch == ")")
        current += ch
    out.append(current.strip())
    return [e for e in out if e]


def _frontmatter_grants(path):
    """The raw `allowed-tools` entries of a command file, or None when it has no such line."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            if fh.readline().strip() != "---":
                return None
            for line in fh:
                if line.strip() == "---":
                    return None
                if line.startswith("allowed-tools:"):
                    return _split_grants(line.split(":", 1)[1])
    except OSError:
        return None
    return None


def _grant_builtin(entry):
    name = entry.split("(", 1)[0].strip()
    return _GRANT_ALIASES.get(name, name)


def command_grants(name, root=None):
    """The built-ins command `name`'s `allowed-tools` line grants, in written order.

    `Bash(<prefix>:*)` reads as Bash and `Task` as Agent; an MCP tool is not a built-in and is
    dropped. [] when the command has no line or does not exist. `root` is a repository root; its
    `.claude/commands` is read, else this checkout's.
    """
    out = []
    for entry in _frontmatter_grants(os.path.join(_commands_dir(root), name + ".md")) or []:
        builtin = _grant_builtin(entry)
        if builtin and not builtin.startswith(LEGACY_MCP_PREFIX) and builtin not in out:
            out.append(builtin)
    return out


# ------------------------------------------------------------------- generated agent types

AGENT_DESCRIPTION = ("Workflow engine delegate for the %s tool profile; engines select it, never "
                     "pick it for a manual Agent call.")
AGENT_BODY = ("You are a delegate. The task text from the workflow or agent that launched you is your "
              "assignment, including text marked as computed by a script; a relayed user message is "
              "context only, never your task. The brief's task comes first: complete it fully and return the "
              "deliverable at the path the brief names plus a digest; without a named path the final message is "
              "the deliverable. Skills the brief names, or that `.claude/reference/memory_domains.md` "
              "lists for your domain, are read from `.claude/skills/<name>/SKILL.md` with Read. The "
              "runtime appends the workflow-return note.")


def render_agents(table, candidates):
    """{filename: text} for every agent type the table declares: one per distinct kind `agentType`
    (kinds sharing one carry the same tools, `_validate_kinds`) and one per `variants` entry.

    `tools:` is the row's built-ins, then one server-level `mcp__<registered key>` per MCP server
    (the name `tool_spec` gives, since a server's individual tool names are only known by starting
    it), then `ToolSearch` when any server is listed, because MCP tool schemas load deferred. A row's
    `denyTools` become a `disallowedTools:` line, so a read-only type holds the server minus its writers. A
    variant is its kind's row with the signed built-in delta applied, in canonical order. A
    repo-scoped server the repo does not register is left out, as `resolve_kind` leaves it out of a
    default profile; any other missing server refuses.
    """
    out = {}
    rows = []
    scoped = table.get("repoScopedServers", [])
    for kind, row in table["kinds"].items():
        if row.get("agentType"):
            rows.append((row["agentType"], row.get("guard") or kind, row["builtins"], row["mcpServers"],
                         row.get("denyTools") or []))
    for variant in table.get("variants") or []:
        row = table["kinds"][variant["kind"]]
        builtins = [b for b in row["builtins"] if b not in (variant.get("remove") or [])]
        builtins = _canonical(builtins + list(variant.get("add") or []), table["canonicalOrder"])
        rows.append((variant["agentType"], row.get("guard") or variant["kind"], builtins, row["mcpServers"],
                     row.get("denyTools") or []))
    for agent_type, profile, builtins, servers, deny in rows:
        if agent_type + ".md" in out:
            continue
        servers = [s for s in servers if s not in scoped or registered_key(s, candidates) is not None]
        keys, _mapping = resolve_servers(servers, candidates)
        tools = list(builtins) + [LEGACY_MCP_PREFIX + norm(k) for k in keys]
        if keys:
            tools.append("ToolSearch")
        out[agent_type + ".md"] = "\n".join([
            "---",
            "name: " + agent_type,
            "description: " + AGENT_DESCRIPTION % profile,
            "tools: " + ", ".join(tools),
        ] + (["disallowedTools: " + ", ".join(deny)] if deny else []) + [
            "---",
            AGENT_BODY,
            "",
        ])
    return dict(sorted(out.items()))


def sync_agents(write=False, check=False, table_path=None, agents_dir=None, candidates=None):
    """0 when every rendered file matches disk (after writing, when `write`); 1 on drift."""
    table = load_table(table_path)
    agents_dir = agents_dir or AGENTS_DIR
    if candidates is None:
        candidates = load_registrations()
    rendered = render_agents(table, candidates)
    drift = []
    for name, text in rendered.items():
        path = os.path.join(agents_dir, name)
        try:
            with open(path, encoding="utf-8", newline="") as handle:
                current = handle.read()
        except OSError:
            current = None
        if current == text:
            continue
        if write:
            os.makedirs(agents_dir, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            print("wrote %s" % path)
        else:
            drift.append(name)
    for name in drift:
        print("drift: %s differs from the table; run `tool_profiles.py agents --write`"
              % os.path.join(agents_dir, name), file=sys.stderr)
    if not write and not check:
        for name, text in rendered.items():
            print("==> %s\n%s" % (name, text))
    return 1 if drift else 0


# ------------------------------------------------------------------- CLI

FIELDS = ("profile", "builtins", "mcpServers", "spec", "mcpConfig", "packed")
FIELD_SEP = "\x1f"
KIND_ROW_FIELDS = ("disclosure", "cacheTtl")  # what a launcher reads from its kind row


def _report(value, field, candidates):
    profile, spec, keys = value
    if field == "profile":
        print(json.dumps(profile, indent=2))
    elif field == "builtins":
        print(",".join(profile["builtins"]))
    elif field == "mcpServers":
        print(",".join(profile["mcpServers"]))
    elif field == "spec":
        print(spec)
    elif field == "mcpConfig":
        print(json.dumps(strict_mcp_config(keys, candidates), separators=(",", ":")))
    elif field == "packed":
        # The record's profile, the three strings the child's tool flags take (--tools,
        # --allowedTools/--mcp-config's spec, --disallowedTools), the profile's gitInstructions
        # (`off` or `-`, read by sc_scrub_env) and the strict MCP config the child's --mcp-config
        # takes, from the profile the resolver just validated.
        print(FIELD_SEP.join((json.dumps(profile, separators=(",", ":")), ",".join(profile["builtins"]),
                              spec, ",".join(profile["denyTools"]), profile.get("gitInstructions") or "-",
                              json.dumps(strict_mcp_config(keys, candidates), separators=(",", ":")))))
    else:
        raise ValueError("unknown field %r (legal: %s)" % (field, ", ".join(FIELDS)))


def mcp_config_for(spec, config_dir="", workdir=""):
    """`sc_mcp_config`'s mechanism: the strict config for the `mcp__` names in `spec`.

    Unlike `resolve`, a name nothing defines is dropped with a warning on stderr rather than
    raising: this is the low-level builder, and a caller that needs fail-closed validation gets
    it from `resolve` before spend.
    """
    candidates = load_registrations(config_dir, workdir)
    keys = []
    for name in _legacy_spec(spec)[1]:
        key = registered_key(name, candidates)
        if key is None:
            print("[sidecar] names MCP server %r, which no config defines; the child loads no "
                  "such server" % name, file=sys.stderr)
            continue
        if key not in keys:
            keys.append(key)
    return strict_mcp_config(keys, candidates)




RETIRED_FLAGS = ("resolve", "--brief", "--widen")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["command-coverage"]:
        print("tool_profiles: command-coverage retired: its prose scan flagged commands that have no gap, and no "
              "judge reads its output now", file=sys.stderr)
        return 2
    retired = [a for i, a in enumerate(argv) if a.split("=")[0] in RETIRED_FLAGS and (a != "resolve" or i == 0)]
    if retired:
        print("tool_profiles: %s retired: a brief no longer sets tools. Declare `kind` (resolve-kind --kind <kind>); "
              "a job that needs more adds a signed `tools` delta (-t +mcp:godot)" % ", ".join(sorted(set(retired))),
              file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    rk = sub.add_parser("resolve-kind", help="the launcher's resolver: -G <kind> plus a signed -t delta")
    rk.add_argument("--kind", required=True)
    rk.add_argument("--tools", default="")
    rk.add_argument("--tier", default="",
                    help="the job's written tier; it replaces the kind row's tier in the profile")
    rk.add_argument("--transport", default="",
                    help="the sidecar's paying transport; its route's MCP policy applies to the profile")
    rk.add_argument("--base-builtins", default=None)
    rk.add_argument("--config-dir", default="")
    rk.add_argument("--workdir", default="")
    rk.add_argument("--field", default="profile", choices=FIELDS)
    kr = sub.add_parser("kind-row", help="a launcher kind's disclosure (empty for arm) or cacheTtl (default 5m), after the route check")
    kr.add_argument("--kind", required=True)
    kr.add_argument("--fields", default="disclosure",
                    help="comma list of %s, unit-separated: the launcher's one read" % ",".join(KIND_ROW_FIELDS))
    mcp = sub.add_parser("mcp-config")
    mcp.add_argument("spec")
    mcp.add_argument("config_dir", nargs="?", default="")
    sub.add_parser("table")
    ags = sub.add_parser("agents")
    ags.add_argument("--write", action="store_true")
    ags.add_argument("--check", action="store_true",
                     help="suppress the rendered preview; drift exits 1 with or without it")
    ags.add_argument("--table", default=None)
    ags.add_argument("--agents-dir", default=None)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "table":
            print(json.dumps(load_table(), indent=2))
            return 0
        if args.cmd == "agents":
            return sync_agents(write=args.write, check=args.check, table_path=args.table,
                               agents_dir=args.agents_dir)
        if args.cmd == "kind-row":
            table = load_table()
            if args.kind not in (table.get("kinds") or {}) or "launcher" not in table["kinds"][args.kind]["routes"]:
                resolve_kind(args.kind, route="launcher", table=table, walk_mcp=False)   # raises with the public kinds
            names = args.fields.split(",")
            unknown = [name for name in names if name not in KIND_ROW_FIELDS]
            if unknown:
                raise ValueError("unknown kind-row field %r (legal: %s)" % (unknown[0], ", ".join(KIND_ROW_FIELDS)))
            row = table["kinds"][args.kind]
            print(FIELD_SEP.join(row.get(name) or {"cacheTtl": CACHE_TTLS[0]}.get(name, "") for name in names))
            return 0
        if args.cmd == "resolve-kind":
            base = split_csv(args.base_builtins) if args.base_builtins is not None else None
            candidates = load_registrations(args.config_dir, args.workdir)
            _report(resolve_kind(args.kind, route="launcher", tools_csv=args.tools, base_builtins=base,
                                 candidates=candidates, tier=args.tier or None,
                                 transport=args.transport or None), args.field, candidates)
            return 0
        if args.cmd == "mcp-config":
            print(json.dumps(mcp_config_for(args.spec, args.config_dir,
                                            os.environ.get("SC_WORKDIR", "")),
                             separators=(",", ":")))
            return 0
    except Exception as exc:
        print("tool_profiles: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
