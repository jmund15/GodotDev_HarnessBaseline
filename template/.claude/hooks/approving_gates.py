#!/usr/bin/env python3
"""Canonical-shape approval for two actions the owner authorized by class that no allow rule covers: a read-only
sidecar fan-out and a submodule PR merge. Process class: an unmet contract falls through to the classifier, never a
deny."""
import json
import os
import re
import shlex
import sys
from collections import namedtuple
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))

from _win_path import native_path  # noqa: E402

Contract = namedtuple("Contract", "name judge shape")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def trusted_root(payload):
    """The session's project root, when the shell's working directory is that root; else None.

    A relative script or path in the command runs from the shell's cwd, so a gate judges the
    command only where that cwd is the project it trusts (CLAUDE_PROJECT_DIR). Anywhere else,
    another checkout's copy of a tool would ride the approval. A payload without `cwd` is judged
    against the project root."""
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not project:
        return None
    root = Path(native_path(project)).resolve()
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    if cwd and os.path.normcase(str(Path(native_path(cwd)).resolve())) != os.path.normcase(str(root)):
        return None
    return root


def allow(reason):
    return {"hookEventName": "PreToolUse", "permissionDecision": "allow",
            "permissionDecisionReason": "Auto-approved: " + reason}


def _inside(path, parent):
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _resolve(root, value):
    """Resolve an argument lexically; reject traversal before any symlink inspection."""
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value)
    if ".." in path.parts:
        return None
    return path if path.is_absolute() else root / path


def _path_has_symlink(root, path):
    """True when any component below `root` is a symlink or a Windows directory junction, which
    `is_symlink()` does not report."""
    if not _inside(path, root):
        return True
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink() or (hasattr(os.path, "isjunction") and os.path.isjunction(current)):
            return True
    return False


def _in_peer_worktree(root, path):
    rel = path.relative_to(root).parts
    return len(rel) >= 2 and rel[0].casefold() == ".claude" and rel[1].casefold() == "worktrees"


def _regular_project_file(root, value):
    """True for a regular file inside the project, outside peer worktrees and reached through no link."""
    root = Path(root).resolve()
    path = _resolve(root, value)
    if path is None or not _inside(path, root) or _path_has_symlink(root, path):
        return False
    return not _in_peer_worktree(root, path) and path.is_file()


def simple_argv(command):
    """Parse exactly one simple shell command, rejecting all shell expansion and chaining."""
    if not isinstance(command, str) or not command.strip():
        return None, "an empty command"
    if command.lstrip().startswith("cd ") and "&&" in command:
        return None, "a `cd … &&` prefix"
    if _ASSIGNMENT.match(command.lstrip()):
        name = command.lstrip().split("=", 1)[0]
        return None, "an environment assignment `%s=`" % name

    quote = None
    for index, char in enumerate(command):
        if quote == "'":
            if char == "'":
                quote = None
            continue
        if quote == '"':
            if char == '"':
                quote = None
            elif char in "$`\\!":
                return None, "shell expansion in double quotes (`%s`)" % char
            continue
        if char in "'\"":
            quote = char
        elif char in ";&|<>()$`{}*?[~!#\\\n\r":
            if char in "<>":
                return None, "a redirection"
            if char == "|":
                return None, "an `||` operator" if command[index:index + 2] == "||" else "a pipe"
            if char == "&":
                return None, "an `&&` operator" if command[index:index + 2] == "&&" else "a background operator"
            if char == ";":
                return None, "a semicolon command separator"
            return None, "shell metacharacter `%s`" % char
    if quote:
        return None, "an unmatched quote"
    try:
        argv = shlex.split(command, posix=True)
    except ValueError:
        return None, "an invalid quoted command"
    if not argv:
        return None, "an empty command"
    if _ASSIGNMENT.match(argv[0]):
        name = argv[0].split("=", 1)[0]
        return None, "an environment assignment `%s=`" % name
    return argv, ""


# A fan-out job holding only these fields can be auto-approved; it names `alias` or `rows` besides the required.
SAFE_JOB_FIELDS = frozenset({
    "label", "alias", "rows", "promptFile", "effort", "kind", "tier", "armDisclosure",
    "cacheTtl", "contextFiles", "schemaFile", "workdir", "transport", "plan", "pick", "spec",
})
REQUIRED_JOB_FIELDS = frozenset({"label", "promptFile", "kind"})
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _parse_fanout_command(command, root):
    words, _why = simple_argv(command)
    if words is None or len(words) < 3 or words[0] not in {"python", "python3"}:
        return None
    script = _resolve(root, words[1])
    expected = (root / ".claude" / "tools" / "sidecar_fanout.py").resolve()
    if script is None or script != expected or not script.is_file() or _path_has_symlink(root, script):
        return None

    jobs = None
    out_dir = None
    index = 2
    while index < len(words):
        word = words[index]
        if word == "--out-dir" and index + 1 < len(words) and out_dir is None:
            out_dir = words[index + 1]
            index += 2
        elif word in ("--detach", "--wait"):
            index += 1
        elif word == "--max-parallel" and index + 1 < len(words):
            try:
                width = int(words[index + 1])
            except ValueError:
                return None
            if not 1 <= width <= 4:
                return None
            index += 2
        elif not word.startswith("-") and jobs is None:
            jobs = word
            index += 1
        else:
            return None
    if jobs is None:
        return None
    jobs_path = _resolve(root, jobs)
    scratch = (root / ".claude" / "scratch").resolve()
    if (jobs_path is None or not _inside(jobs_path, scratch) or jobs_path.suffix.lower() != ".json"
            or not jobs_path.is_file() or _path_has_symlink(root, jobs_path)):
        return None
    output_path = _resolve(root, out_dir) if out_dir else jobs_path.parent / "fanout"
    if output_path is None or not _inside(output_path, scratch) or _path_has_symlink(root, output_path):
        return None
    return jobs_path


def _fanout_jobs(path, registry):
    """The jobs file's jobs in sidecar_fanout's own field names, or None where sidecar_fanout refuses it."""
    try:
        import sidecar_fanout
        jobs, shared, _spill = sidecar_fanout.load_jobs(path)
        return [sidecar_fanout.normalize_job(job, registry, shared) for job in jobs]
    except (Exception, SystemExit):
        return None


def _safe_kinds():
    """The kinds a jobs file may name and still auto-approve: the table's public rows. Empty (nothing
    approves) when the table cannot be read."""
    try:
        import tool_profiles
        return frozenset(tool_profiles.public_kinds())
    except Exception:
        return frozenset()


def _listed_rows(job):
    """[(alias, effort)] the job lists: its `rows` in order, else its one `alias` + `effort`. Empty where it names
    neither, or `rows` beside `alias` or `effort` (`sidecar_fanout.normalize_job` refuses both), or `rows` is
    not a non-empty object."""
    if "rows" in job:
        rows = job["rows"]
        if "alias" in job or "effort" in job or not isinstance(rows, dict) or not rows:
            return []
        return list(rows.items())
    return [(job["alias"], job.get("effort"))] if "alias" in job else []


def _safe_fanout_job(job, root, registry):
    import model_registry
    if not isinstance(job, dict) or not REQUIRED_JOB_FIELDS <= job.keys():
        return False
    rows = _listed_rows(job)
    if not rows:
        return False
    if not job.keys() <= SAFE_JOB_FIELDS:
        return False
    if not isinstance(job["label"], str) or not LABEL_RE.fullmatch(job["label"]):
        return False
    if job.get("kind") not in _safe_kinds() or job.get("workdir", ".") != ".":
        return False
    if not _regular_project_file(root, job.get("promptFile")):
        return False
    context_files = job.get("contextFiles", [])
    if not isinstance(context_files, list) or not all(
        _regular_project_file(root, path) for path in context_files
    ):
        return False
    schema = job.get("schemaFile")
    if schema is not None and not _regular_project_file(root, schema):
        return False
    for field in ("alias", "effort", "transport", "plan"):
        if field in job and not isinstance(job[field], str):
            return False
    safe = frozenset(model_registry.EFFORT_ORDER) - {"ultra"}  # `ultra` falls to the owner
    if "effort" in job and job["effort"] not in safe:
        return False
    served = []
    for alias, effort in rows:
        if not isinstance(alias, str) or (effort is not None and effort not in safe):
            return False
        try:
            entry = model_registry.resolve(alias, registry)
            available = model_registry.model_available(alias, registry)
            plans = model_registry.plans_of(entry.get("transport"), registry)
        except Exception:
            return False
        if not available or job.get("transport", entry.get("transport")) != entry.get("transport"):
            return False
        served.append((entry.get("transport"), plans))
    # The fan-out runs a `rows` job on the row its plan pays for, so a named plan need serve only one row.
    if "plan" in job:
        return any(job["plan"] in plans for _transport, plans in served)
    return all(transport in plans for transport, plans in served)


def _fanout_judge(argv, root):
    refused = False, "its jobs file or a job path did not pass this fan-out validation"
    root = Path(root).resolve()
    jobs_path = _parse_fanout_command(shlex.join(argv), root)
    if jobs_path is None:
        return refused
    try:
        import model_registry
        registry = model_registry.load()
    except Exception:
        return refused
    jobs = _fanout_jobs(jobs_path, registry)
    ok = (isinstance(jobs, list) and 0 < len(jobs) <= 8
          and len({job.get("label") for job in jobs if isinstance(job, dict)}) == len(jobs)
          and all(_safe_fanout_job(job, root, registry) for job in jobs))
    return (True, "") if ok else refused


_GITMODULES_REPO = re.compile(r"^\s*url\s*=\s*(?:\S+?[:/])?([\w.-]+/[\w.-]+?)(?:\.git)?\s*$", re.M)


def _submodule_repos(root):
    """`owner/name` of every repo the project's `.gitmodules` names; empty when it has none."""
    try:
        with open(os.path.join(root, ".gitmodules"), encoding="utf-8") as handle:
            return frozenset(_GITMODULES_REPO.findall(handle.read()))
    except OSError:
        return frozenset()


def _submodule_merge_shape(argv, root):
    """A numbered PR of a repo the project's `.gitmodules` names, merged by merge commit. Every other
    merge, the project's own repo included, stays with the classifier."""
    if argv[:3] != ["gh", "pr", "merge"] or len(argv) < 4 or not argv[3].isdigit():
        return False, "the command is not `gh pr merge <number>`"
    rest, repo, method, index = argv[4:], None, None, 0
    while index < len(rest):
        flag = rest[index]
        if flag == "--repo" and repo is None and index + 1 < len(rest):
            repo, index = rest[index + 1], index + 2
        elif flag == "--match-head-commit" and index + 1 < len(rest) \
                and re.fullmatch(r"[0-9a-f]{7,40}", rest[index + 1]):
            index += 2
        elif flag == "--merge" and method is None:
            method, index = flag, index + 1
        elif flag == "--delete-branch":
            index += 1
        else:
            return False, "an unreviewed merge flag `%s`" % flag
    repos = _submodule_repos(root)
    if repo not in repos:
        return False, "`--repo` must be one of the .gitmodules repos: %s" % (", ".join(sorted(repos)) or "none")
    if method is None:
        return False, "the merge method must be `--merge`"
    return True, ""


def owning_contract(argv, root):
    if not argv:
        return None
    root = Path(root).resolve()
    if argv[:3] == ["gh", "pr", "merge"]:
        return next(c for c in CONTRACTS if c.name == "submodule-pr-merge")
    if argv[0] in ("python", "python3") and len(argv) > 1:
        script = _resolve(root, argv[1].replace("\\", "/"))
        if script is not None and script == root / ".claude" / "tools" / "sidecar_fanout.py":
            return next(c for c in CONTRACTS if c.name == "sidecar-fanout")
    return None


def _candidate_contracts(command, root):
    import sidecar_argv
    candidates = []
    for segment in sidecar_argv.shell_segments(command):
        words = sidecar_argv.strip_redirections(segment)
        for index, word in enumerate(words):
            if word in ("python", "python3", "gh") and index + 1 < len(words):
                candidates.append(words[index:])
    return [owning_contract(argv, root) for argv in candidates]


def _contract_reason(contract, command, root):
    argv, why = simple_argv(command)
    if argv is None:
        return why
    return contract.judge(argv, root)[1]


def explain(payload):
    if not isinstance(payload, dict):
        return None
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return None
    root = trusted_root(payload)
    try:
        base = root or Path(payload.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
        contracts = _candidate_contracts(command, base)
    except Exception:
        return None
    contract = next((item for item in contracts if item is not None), None)
    if contract is None:
        return None
    argv, shape_why = simple_argv(command)
    if argv is None:
        why = shape_why
    elif root is None:
        why = "the shell's working directory is not the project root; run it from the project root"
    else:
        why = _contract_reason(contract, command, root) or "the command did not meet the gate's checks"
    return "%s gate owns this command but did not approve it: %s. Canonical shape: %s." % (
        contract.name, why, contract.shape)


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    if not isinstance(payload, dict) or payload.get("tool_name") != "Bash":
        return
    tool_input = payload.get("tool_input") or {}
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    root = trusted_root(payload)
    if root is None:
        return
    argv, _why = simple_argv(command)
    if argv is None:
        return
    contract = owning_contract(argv, root)
    if not contract:
        return
    ok, reason = contract.judge(argv, root)
    if ok:
        sys.stdout.write(json.dumps({"hookSpecificOutput": allow("%s: canonical shape" % contract.name)}))


CONTRACTS = (
    Contract("sidecar-fanout", _fanout_judge,
             "`python3 .claude/tools/sidecar_fanout.py` with validated jobs under scratch"),
    Contract("submodule-pr-merge", _submodule_merge_shape,
             "`gh pr merge <number> --repo <a repo named in .gitmodules> --merge [--delete-branch] "
             "[--match-head-commit <sha>]`"),
)

if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
