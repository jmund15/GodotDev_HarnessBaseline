#!/usr/bin/env python3
"""Proof of the native-side tool profile: declared, injected and denied.

  1. a declared job's profile resolves with its delta;
  2. a job that declares nothing has no request, never a default kind;
  4. a sidecar's `-G`/`-t` resolve through the SAME resolver, marked strict;
  5. `tools.add`/`tools.remove` reach the launcher as the one signed `-t` grammar;
  6. a row's `agentType` rides in the resolved profile, and `agents --check` fails when the
     generated `.claude/agents/` files drift from the table;
  7. the `agent-type` enforcement label is accepted.

Native rows default to `inherited`: the Workflow/Agent runtime restricts no per-child MCP, so the
profile recorded is the caller's REQUEST with its effective MCP unknown. Only an engine that
actually launched a job as the row's generated agent type stamps `agent-type` on that job.
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.dirname(HERE)

sys.path.insert(0, HERE)
import _mcp_plant  # noqa: E402

# The servers a profile resolves are registrations of the machine and the project, which differ per
# project: the proof plants the four the table names, so it reads neither this machine's config nor this project's.
_mcp_plant.plant()
sys.path.insert(0, os.path.join(CLAUDE, "hooks"))
sys.path.insert(0, os.path.join(CLAUDE, "tools"))
import _dispatch_pins as dp  # noqa: E402
import sidecar_fanout  # noqa: E402
import workflow_provider_guard as guard  # noqa: E402

FAIL = 0
RAN = 0


def check(label, expected, actual):
    global FAIL, RAN
    RAN += 1
    if actual == expected:
        print("OK   %s" % label)
    else:
        print("FAIL %s: expected %r, got %r" % (label, expected, actual))
        FAIL = 1


def raises(label, needle, fn):
    global FAIL, RAN
    RAN += 1
    try:
        fn()
    except Exception as exc:
        if needle in str(exc):
            print("OK   %s -> %s" % (label, exc))
        else:
            print("FAIL %s: raised %r, wanted %r" % (label, str(exc), needle))
            FAIL = 1
        return
    print("FAIL %s: no error raised" % label)
    FAIL = 1


def workflow(payload_jobs):
    return {"tool_name": "Workflow",
            "tool_input": {"scriptPath": ".claude/workflows/dispatch.js",
                           "args": json.dumps({"jobs": payload_jobs})}}


REVIEW_JOB = {"label": "k1", "model": "sonnet", "effort": "low", "kind": "reviewer"}
DELTA_JOB = {"label": "k3", "model": "sonnet", "effort": "low", "kind": "reviewer",
             "tools": {"add": ["mcp:godot"], "remove": []}}
PLAIN_JOB = {"label": "k2", "model": "sonnet", "effort": "low"}

# ---- 1. a declared job's profile resolves, alone, and a job that declares none has none


def resolved(job):
    return dp.resolve_request(dp.profile_request(job))


_review = resolved(REVIEW_JOB)
check("a native profile restricts no MCP server", "inherited", _review["enforcement"])
check("the profile holds the resolved servers and built-ins", True,
      {"semantic-search", "git"} <= set(_review["mcpServers"]) and {"Read", "Glob", "Grep"} <= set(_review["builtins"]))
raises("a native delta with no covering agent file names the missing file", "no covering agent file", lambda: resolved(DELTA_JOB))
raises("an unknown server is named", "nosuch", lambda: resolved(dict(DELTA_JOB, tools={"add": ["mcp:nosuch"], "remove": []})))
check("an undeclared job has no request", None, dp.profile_request(PLAIN_JOB))
check("a whole kind vector resolves through the same resolver",
      ["Read", "Glob", "Grep", "Edit", "Write", "Bash"],
      dp.resolve_request({"kind": "author"})["builtins"])
raises("an absent kind is refused, not defaulted", "kind",
       lambda: dp.resolve_request({"kind": None, "add": [], "remove": []}))

# ---- 4. the guard's deny and injection
check("a valid call is not refused", None, guard.tool_profile_refusal(workflow([REVIEW_JOB])))
check("a dispatch.js job naming no kind is refused", True,
      "names no kind" in (guard.tool_profile_refusal(workflow([PLAIN_JOB])) or ""))
check("an invalid delta is refused before any agent call",
      True, bool(guard.tool_profile_refusal(workflow([{"label": "k3", "model": "sonnet",
                                                       "kind": "reviewer",
                                                       "tools": {"add": ["mcp:nosuch"],
                                                                 "remove": []}}]))))
check("a signed string delta with no covering agent file is refused before launch", True,
      "no covering agent file" in (guard.tool_profile_refusal(workflow([
          {"label": "shell", "model": "sonnet", "kind": "scout", "tools": "-Grep"}])) or ""))
check("a +Bash grant a kind's row already holds changes nothing, so it needs no agent file", None,
      guard.tool_profile_refusal(workflow([
          {"label": "shell", "model": "sonnet", "kind": "reviewer", "tools": "+Bash"}])))
check("an unsigned Workflow tools string fails before launch", True,
      "signed" in (guard.tool_profile_refusal(workflow([
          {"label": "shell", "model": "sonnet", "kind": "reviewer", "tools": "Bash"}])) or ""))
# ---- 4b. a job's declared operations (`runs`, `writes`) are checked against its kind's resolved tools
check("a reviewer declaring a write is refused before launch, naming kind author", True,
      "kind author" in (guard.declared_operations_refusal(workflow([dict(REVIEW_JOB, writes=["out.md"])])) or ""))
check("...naming the job", True,
      "k1" in (guard.declared_operations_refusal(workflow([dict(REVIEW_JOB, writes=["out.md"])])) or ""))
_two = guard.declared_operations_refusal(workflow([dict(REVIEW_JOB, writes=["out.md"]),
                                                   dict(REVIEW_JOB, label="k2", writes=["two.md"])])) or ""
check("every misdeclared job is named in the one deny", True, "'k1'" in _two and "'k2'" in _two)
check("an author declaring a write passes", None, guard.declared_operations_refusal(
    workflow([dict(REVIEW_JOB, kind="author", writes=["out.md"], runs=["python3 x.py"])])))
check("a reviewer declaring only reads passes", None,
      guard.declared_operations_refusal(workflow([dict(REVIEW_JOB, runs=["git log -S x"], writes=[])])))
check("a job declaring nothing is not refused: the preflight names it unchecked", None,
      guard.declared_operations_refusal(workflow([REVIEW_JOB])))
check("a dispatch.js reviewer declaring a write, with the args as a JSON string, is refused too", True, "kind author" in (
    guard.declared_operations_refusal({"tool_name": "Workflow", "tool_input": {
        "scriptPath": ".claude/workflows/dispatch.js",
        "args": json.dumps({"jobs": [{"label": "a1", "model": "sonnet", "effort": "low", "kind": "reviewer",
                                      "writes": ["out.md"]}]})}}) or ""))
check("a string `runs` is refused naming the list shape", True, "must be a list" in (
    guard.declared_operations_refusal(workflow([dict(REVIEW_JOB, runs="git log")])) or ""))

# A declared `/<name>` resolves against the call's checkout (`cwd`), not the one the session started in.
_ROOTS = {}
for _name, _grants in (("fan", "Workflow"), ("plain", "Bash(git grep:*)")):
    _ROOTS[_name] = os.path.join(tempfile.mkdtemp(prefix="wtp_call_"), _name)
    os.makedirs(os.path.join(_ROOTS[_name], ".claude", "commands"))
    with open(os.path.join(_ROOTS[_name], ".claude", "commands", "deploy.md"), "w", encoding="utf-8", newline="\n") as _fh:
        _fh.write("---\nallowed-tools: %s\n---\nbody\n" % _grants)


def _call_in(root, runs):
    payload = workflow([dict(REVIEW_JOB, runs=runs)])
    payload["cwd"] = root
    return guard.declared_operations_refusal(payload)


check("a declared command granting Workflow in the call checkout is refused naming it", True,
      all(word in (_call_in(_ROOTS["fan"], ["/deploy"]) or "") for word in ("/deploy", "Workflow")))
check("the same name granting only Bash in the call checkout is admitted", None, _call_in(_ROOTS["plain"], ["/deploy"]))
check("a brief that merely orders a fan-out is no declaration: the call is admitted", None,
      guard.declared_operations_refusal(workflow([dict(REVIEW_JOB, runs=["git log -S x"])])))

injected = guard.transport_injection(workflow([REVIEW_JOB]), "anthropic")
args = json.loads(injected["args"]) if isinstance(injected["args"], str) else injected["args"]
check("the resolved profile rides in args.__toolProfiles", "lane-review",
      args["__toolProfiles"]["k1"]["agentType"])
check("the injected profile keeps its registrations",
      "plugin:semantic-search:semantic-search",
      args["__toolProfiles"]["k1"]["mcpRegistrations"]["semantic-search"])
check("the call carries its kind's row and the engine's verifier profile", ["k1", "verify"], sorted(args["__toolProfiles"]))

# ---- 5. a sidecar's -G/-t resolve through the same resolver
_side = dp.resolve_request({"kind": "scout", "toolsCsv": "+mcp:godot"}, enforcement=dp.STRICT, route="launcher")
check("a sidecar's profile is strict and carries its delta", ("strict", True), (_side["enforcement"], "godot" in _side["mcpServers"]))
raises("an absolute -t list is refused: a kind takes a signed delta only", "absolute tool list",
       lambda: dp.resolve_request({"kind": "scout", "toolsCsv": "Read,Glob,Grep"}, enforcement=dp.STRICT, route="launcher"))

# ---- 6. a fan-out job's delta becomes the one signed -t grammar
check("the signed csv", "+Bash,-mcp:git",
      sidecar_fanout.tool_profiles.signed_csv(["Bash"], ["mcp:git"]))
import tempfile  # noqa: E402
import model_registry  # noqa: E402
from _capacity_fixtures import write_capacity_cache  # noqa: E402
# A plan job asks whether its plan may take it: a planted meter, never this machine's login.
os.environ["PROVIDER_CAPACITY_CACHE"] = os.path.join(tempfile.mkdtemp(), "capacity.json")
os.environ["SIDECAR_EXHAUSTED_DIR"] = tempfile.mkdtemp()
write_capacity_cache(os.environ["PROVIDER_CAPACITY_CACHE"], model_registry.load())
prompt = os.path.join(tempfile.mkdtemp(), "p.md")
open(prompt, "w").write("brief\n")
job = {"label": "j1", "alias": "haiku", "kind": "scout", "promptFile": prompt, "plan": "anthropic",
       "tools": {"add": ["Bash"], "remove": ["mcp:git"]}}
_label, argv, _out = sidecar_fanout.plan_job(job, None, tempfile.mkdtemp())
check("the delta reaches the launcher as -t", "+Bash,-mcp:git", argv[argv.index("-t") + 1])
raises("an absolute tools csv beside a delta", "cannot be combined",
       lambda: sidecar_fanout.plan_job({"label": "j2", "alias": "haiku", "kind": "scout", "promptFile": prompt,
                                        "plan": "anthropic",
                                        "toolsCsv": "Read,Glob,Grep",
                                        "tools": {"add": ["Bash"]}}, os.environ.get("SC_JOBS"),
                                       tempfile.mkdtemp()))

# ---- 7. nothing falls to a default: the retired default rows are gone
check("the hook carries no profile defaults injection", False, hasattr(dp, "profile_defaults"))
_ti = guard.transport_injection(workflow([REVIEW_JOB]), "anthropic")
_a = json.loads(_ti["args"]) if isinstance(_ti["args"], str) else _ti["args"]
check("the Workflow injection carries no __toolProfileDefaults and no __coverage", [],
      [k for k in ("__toolProfileDefaults", "__coverage", "__skillIndex", "__shapeTiers") if k in _a])
raises("the arm kind is not a native kind", "arm", lambda: dp.resolve_request({"kind": "arm"}))


# ---- 9. every runnable agent() site reports a label-matched TOOL-PROFILES entry
import glob  # noqa: E402
import subprocess  # noqa: E402
WF = os.path.join(CLAUDE, "workflows")
RETIRED = tuple(os.path.basename(p) for p in glob.glob(os.path.join(WF, "*.js"))
                if "RETIRED FOR DISPATCH" in open(p, encoding="utf-8").read())
sites = []
for path in sorted(glob.glob(os.path.join(WF, "*.js"))):
    text = open(path, encoding="utf-8").read()
    if "agent(" in text and os.path.basename(path) not in RETIRED:
        sites.append((os.path.basename(path), text))
# The engine list is enumerated from the folder, not hand-counted: a new engine should not force an edit here.
from _walk_files import walk_files  # noqa: E402
tracked = [os.path.basename(f) for f in walk_files(os.path.dirname(CLAUDE), ".claude/workflows", (".js",))]
unlisted = [n for n in tracked if os.path.isfile(os.path.join(WF, n)) and n not in RETIRED
            and n not in {name for name, _ in sites}
            and "agent(" in open(os.path.join(WF, n), encoding="utf-8").read()]
check("every tracked agent() engine is in the enumeration", [], unlisted)
silent = [name for name, text in sites if "TOOL-PROFILES" not in text]
check("no runnable workflow is silent about its tool profiles", [], silent)
check("the retired 26th is excluded because it refuses before any agent() call", False,
      any(name in RETIRED for name, _ in sites))
retired_reads = [name for name, text in sites if any(
    word in text for word in ("__toolProfileDefaults", "__coverage", "__skillIndex", "__shapeTiers"))]
check("no workflow reads a retired injection", [], retired_reads)

# ---- 10. a row's agentType rides in the resolved profile; a row without one adds none
import shutil  # noqa: E402
import subprocess  # noqa: E402
TP_CLI = os.path.join(CLAUDE, "tools", "tool_profiles.py")
TABLE = os.path.join(CLAUDE, "guards", "tool_profiles.json")
AGENTS_DIR = os.path.join(CLAUDE, "agents")  # the project's committed files: test_tool_profiles_committed_agents.py


def tp_cli(*argv):
    return subprocess.run([sys.executable, TP_CLI] + list(argv), capture_output=True, text=True)


def cli_profile(kind):
    run = tp_cli("resolve-kind", "--kind", kind, "--field", "profile")
    try:
        return json.loads(run.stdout)
    except ValueError:
        return {"__stderr__": run.stderr}


check("resolve-kind reviewer carries the row's agentType", "lane-review",
      cli_profile("reviewer").get("agentType"))
check("resolve-kind arm carries no agentType", False, "agentType" in cli_profile("arm"))

# ---- 11. generated agent definitions match the table; a planted table edit is drift
_tmp = tempfile.mkdtemp()
_gen_agents = os.path.join(_tmp, "generated")
tp_cli("agents", "--write", "--agents-dir", _gen_agents)
check("the rendered agent files check clean against the table", 0,
      tp_cli("agents", "--check", "--agents-dir", _gen_agents).returncode)
_planted = os.path.join(_tmp, "tool_profiles.json")
with open(TABLE, encoding="utf-8") as _h:
    _table = json.load(_h)
_table["kinds"]["author"]["builtins"].append("TodoWrite")
with open(_planted, "w", encoding="utf-8", newline="\n") as _h:
    json.dump(_table, _h)
_tmp_agents = os.path.join(_tmp, "agents")
shutil.copytree(_gen_agents, _tmp_agents)
check("a planted table edit fails the drift check with the drift code", 1,
      tp_cli("agents", "--check", "--table", _planted, "--agents-dir", _tmp_agents).returncode)
tp_cli("agents", "--write", "--table", _planted, "--agents-dir", _tmp_agents)
check("--write clears the drift", 0,
      tp_cli("agents", "--check", "--table", _planted, "--agents-dir", _tmp_agents).returncode)
_review_agent = os.path.join(_gen_agents, "lane-review.md")
_text = open(_review_agent, encoding="utf-8").read() if os.path.exists(_review_agent) else ""
check("lane-review.md names its type", True, "\nname: lane-review\n" in _text)
check("lane-review.md carries the one-line description", True,
      "\ndescription: Workflow engine delegate for the review tool profile; engines select it, "
      "never pick it for a manual Agent call.\n" in _text)
_tools = next((ln[len("tools: "):] for ln in _text.splitlines() if ln.startswith("tools: ")), "")
check("lane-review.md's tools start with the row's built-ins", ["Read", "Glob", "Grep"],
      _tools.split(", ")[:3])
check("lane-review.md lists ToolSearch because the row names an MCP server", True,
      _tools.endswith(", ToolSearch"))
check("lane-review.md grants no Skill tool", False, "Skill" in _tools.split(", "))
check("lane-review.md's body is the delegate system prompt", True,
      _text.rstrip("\n").endswith("The runtime appends the workflow-return note."))
_declared = sorted({r["agentType"] + ".md" for r in json.load(open(
    os.path.join(os.path.dirname(AGENTS_DIR), "guards", "tool_profiles.json"), encoding="utf-8"))["kinds"].values()
    if r.get("agentType")})
check("the table declares survey, review, author, verify and gate agent types",
      ["lane-author.md", "lane-gate.md", "lane-review.md", "lane-survey.md", "lane-verify.md"],
      _declared)
check("only kinds and variants that declare agentType render a file", _declared,
      sorted(os.listdir(_gen_agents)))
for _name in _declared:
    _t = open(os.path.join(_gen_agents, _name), encoding="utf-8").read()
    check(_name + " grants no Skill tool", False, "Skill" in _t.split("tools:", 1)[1].split("\n", 1)[0].split(", "))

# ---- 12. the agent-type enforcement label is accepted
try:
    _at = dp.resolve_request({"kind": "reviewer"}, enforcement="agent-type")
except Exception as exc:
    _at = {"__error__": str(exc)}
check("an agent-type profile keeps its label", "agent-type", _at.get("enforcement"))
check("an agent-type profile names its row's servers as effective", "semantic-search, git",
      _at.get("effectiveMcp"))
raises("an unknown enforcement label", "enforcement",
       lambda: dp.resolve_request({"kind": "reviewer"}, enforcement="bogus"))

# ---- 13. a brief's wording never sets tools: the removed coverage surfaces stay removed
import tool_profiles as tp  # noqa: E402
check("the brief-derived coverage functions are gone", [],
      [n for n in ("brief_requirements", "brief_refusal", "check_brief_files", "widenable_needs", "coverage_for",
                   "coverage_of", "job_defaults") if hasattr(tp, n)])
check("resolve-kind has no --brief flag", True, "--brief" not in tp_cli("resolve-kind", "--help").stdout)
check("the coverage module is deleted", False, os.path.exists(os.path.join(CLAUDE, "hooks", "_brief_coverage.py")))

# ---- 14. a planted native command per kind runs as its agent type; a stale +Bash grant changes none
for _kind, _tools, _agent in (("scout", None, "lane-survey"), ("reviewer", None, "lane-review"),
                              ("reviewer", "+Bash", "lane-review"), ("author", None, "lane-author"),
                              ("judge", None, "lane-review")):
    _job = {"label": "planted", "model": "sonnet", "effort": "low", "kind": _kind}
    if _tools:
        _job["tools"] = _tools
    check("a native %s job%s runs as %s" % (_kind, " with %s" % _tools if _tools else "", _agent), _agent,
          guard._tool_profiles(workflow([_job]))["planted"]["agentType"])

# ---- 15. every engine that reads a call-level `__kindProfile` is one the hook resolves it for
_WF_DIR = os.path.join(CLAUDE, "workflows")
_readers = sorted(f[:-3] for f in os.listdir(_WF_DIR)
                  if f.endswith(".js") and "__kindProfile" in open(os.path.join(_WF_DIR, f), encoding="utf-8").read())
check("every single-kind engine is in the hook's CALL_KIND_ENGINES", [],
      [e for e in _readers if e not in guard.CALL_KIND_ENGINES])
check("...and a call to one resolves its row", "lane-review",
      guard.call_kind_profile({"tool_name": "Workflow", "tool_input": {
          "scriptPath": ".claude/workflows/" + _readers[0] + ".js", "args": {"kind": "reviewer"}}})["agentType"])
raises("...and a kindless call to one is refused", "kind",
       lambda: guard.call_kind_profile({"tool_name": "Workflow", "tool_input": {
           "scriptPath": ".claude/workflows/" + _readers[0] + ".js", "args": {}}}))

# ---- 16. a read-only kind's agent file withholds write_doc; the author's does not
def _disallowed(name):
    for line in open(os.path.join(_gen_agents, name), encoding="utf-8").read().split("---")[1].splitlines():
        if line.startswith("disallowedTools:"):
            return line.split(":", 1)[1].strip()
    return None
for _name in ("lane-survey.md", "lane-review.md"):
    check(_name + " withholds ai-worker write_doc", "mcp__ai-worker__write_doc", _disallowed(_name))
check("lane-author.md carries no disallowedTools line", None, _disallowed("lane-author.md"))

if RAN < 70:
    print("FAIL expected >= 70 cases, ran %d" % RAN)
    FAIL = 1
print("%s test_workflow_tool_profiles (%d cases)" % ("PASS" if not FAIL else "FAIL", RAN))
sys.exit(FAIL)
