#!/usr/bin/env python3
"""Guard that every runnable test suite is either gated or deliberately excluded.

/regression_gate runs only the `FullyQualifiedName~Tests.<X>` filters its scripts issue. A `[TestSuite]`
under a top-level directory of the project's tests root (`adaptation.json` `tests_root`) whose namespace
no filter selects compiles, passes review, and is never executed by any gate: green build, green gate,
zero coverage.

A directory of measurement or simulation batteries (no per-commit correctness signal, minutes of wall
time) is a deliberate exclusion. The project names each one with its rationale under `adaptation.json`
`ungated_test_dirs` ({directory: rationale}), so the exclusion is data a reviewer reads, never an
oversight; the shared guard carries none of its own, and a name with no written rationale is not one.

Detection follows file-scoped and nested block namespaces and suite attributes on concrete
classes/records, ignoring comments and string literals. Directory placement alone cannot prove
coverage. The gated prefixes are read from the executable PowerShell filter sources, never a copied list,
so a filter the gate drops turns every suite under it ungated.

Escape hatch: add the directory to `ungated_test_dirs` with a written rationale (that IS the sanctioned
third remedy, not a bypass). Blanket-disable with HARNESS_ALLOW_UNGATED_TEST_DIR=1.

Modes:
    test_suite_gate_coverage_guard.py           # scan the tree; exit 1 on any un-accounted suite dir

Not registered in settings.json. scripts/StaticGuards.ps1 runs the standalone mode before the
regression gate's build and verify.ps1's suites.
"""
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _checkout_root import repo_arg  # noqa: E402
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import adaptation  # noqa: E402

REPO = Path(__file__).resolve().parents[2]


def tests_root_rel():
    """The project's tests root, relative to REPO (`adaptation.json` `tests_root`)."""
    return adaptation.get(REPO / ".claude", "tests_root")


def excluded_dirs():
    """Directory -> rationale for each `<tests root>/<X>/` the project leaves un-gated (`adaptation.json`
    `ungated_test_dirs`); an entry whose rationale is not a non-empty string is not an exclusion."""
    rows = adaptation.get(REPO / ".claude", "ungated_test_dirs") or {}
    return {name: why for name, why in rows.items() if isinstance(why, str) and why.strip()}


# The two files that define what the gate actually runs.
FILTER_SOURCES = (
    Path(".claude/scripts/regression_gate.ps1"),
    Path(".claude/scripts/IntegrationBatches.ps1"),
)
FILTER = re.compile(r"FullyQualifiedName~Tests\.([A-Za-z0-9_]+)")

def runnable_namespaces(lines):
    """Read C# namespace scopes and real suite attributes, ignoring comments/literals."""
    text = "\n".join(lines)
    text = re.sub(r'//[^\n]*|/\*[\s\S]*?\*/|@"(?:""|[^"])*"|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', ' ', text)
    tokens = re.findall(r'[A-Za-z_][A-Za-z_0-9]*|[.{};\[\],()]', text)
    scopes, namespace, file_namespace, attributes = [], "", "", False
    found = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == 'namespace':
            j = i + 1
            parts = []
            while j < len(tokens) and tokens[j] not in ('{', ';'):
                parts.append(tokens[j]); j += 1
            name = ''.join(parts)
            if j < len(tokens) and tokens[j] == ';':
                file_namespace = name; namespace = name
            else:
                scopes.append(namespace)
                namespace = '.'.join(p for p in (namespace, name) if p)
            i = j + 1; continue
        if token == '[':
            j = i + 1
            while j < len(tokens) and tokens[j] != ']':
                j += 1
            attributes = attributes or any(t in ('TestSuite', 'TestSuiteAttribute') for t in tokens[i+1:j])
            i = j + 1; continue
        if token in ('class', 'record'):
            # Modifiers since the preceding structural delimiter belong to this type.
            start = i - 1
            while start >= 0 and tokens[start] not in ('}', '{', ';', ']'):
                start -= 1
            if attributes and 'abstract' not in tokens[start+1:i]:
                class_index = i + 2 if token == 'record' and tokens[i+1:i+2] in (['class'], ['struct']) else i + 1
                class_name = tokens[class_index] if class_index < len(tokens) else ''
                found.append('.'.join(p for p in (namespace or file_namespace, class_name) if p))
            attributes = False
        if token == '{':
            scopes.append(namespace)
        elif token == '}':
            namespace = scopes.pop() if scopes else file_namespace
            attributes = False
        elif token == ';':
            attributes = False
        i += 1
    return found


def declares_runnable_suite(lines):
    return bool(runnable_namespaces(lines))


def suite_files(directory):
    """Sorted rel-posix paths under `directory` that declare a runnable [TestSuite]."""
    found = []
    for path in sorted(directory.rglob("*.cs")):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        if declares_runnable_suite(lines):
            found.append(path.relative_to(REPO).as_posix())
    return found


def declared_filters():
    """Suite names the gate actually issues `FullyQualifiedName~Tests.<X>` filters for."""
    names = set()
    for rel in FILTER_SOURCES:
        path = REPO / rel
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            text = re.sub(r'<#[\s\S]*?#>|(?m:^\s*#.*$)', '', text)
        except OSError:
            continue
        names.update(FILTER.findall(text))
    return names


def covered_by_filters(qualified_name, filters):
    for name in filters:
        if name != 'Integration' and 'Tests.' + name in qualified_name:
            return True
    if 'Integration' not in filters:
        return False
    directory = REPO / tests_root_rel() / 'Integration'
    if not directory.is_dir():
        return False
    # Match Get-IntegrationSegments: direct directories and the first class in
    # each root file generate trailing-dot clauses (class methods add that dot).
    segments = [p.name for p in directory.iterdir() if p.is_dir()]
    for path in directory.glob('*.cs'):
        match = re.search(r'class\s+(\w+)', path.read_text(encoding='utf-8'))
        if match:
            segments.append(match[1])
    return any('Tests.Integration.' + segment + '.' in qualified_name + '.' for segment in segments)


def find_violations(authored=None):
    """Return [(kind, name, detail)] -- kind is 'ungated' (a suite no gate filter selects) or 'uncovered'
    (a suite file it could not read). `authored` is what `Publication.authored` returns for a merge -- None to
    judge every suite file."""
    findings = []
    filters = declared_filters()
    tests_root = REPO / tests_root_rel()
    if not tests_root.is_dir():
        return findings
    excluded = excluded_dirs()
    for directory in sorted(p for p in tests_root.iterdir() if p.is_dir()):
        name = directory.name
        if name in excluded:
            continue
        files = []
        for path in sorted(directory.rglob("*.cs")):
            rel = path.relative_to(REPO).as_posix()
            if authored is not None and rel not in authored:
                continue
            try:
                namespaces = runnable_namespaces(path.read_text(encoding="utf-8").splitlines())
            except (OSError, UnicodeError) as exc:
                findings.append(("uncovered", name, rel + " " + type(exc).__name__))
                continue
            if any(not covered_by_filters(ns, filters) for ns in namespaces):
                files.append(rel)
        if files:
            findings.append(("ungated", name, ", ".join(files)))
    return findings


def report(findings):
    print(
        f"[test-suite-gate-coverage-guard] {len(findings)} suite-coverage violation(s):",
        file=sys.stderr,
    )
    root = tests_root_rel()
    for kind, name, detail in findings:
        print(f"  {kind}  {root}/{name}  |  {detail}", file=sys.stderr)
    gated = ", ".join("Tests." + name for name in sorted(declared_filters())) or "none"
    print(
        f"\nA [TestSuite] under a top-level {root}/<X>/ whose namespace no gate filter selects is compiled, "
        f"reviewed, and never run (the gate filters: {gated}). Resolve each one of three ways: (1) move it "
        "under a gated directory and rename its namespace to match a filter; (2) gate it -- add the filter "
        f"call to {' or '.join(rel.as_posix() for rel in FILTER_SOURCES)} AND a `suites.<X>` entry to "
        "Tests/regression_baseline.json; (3) if "
        "it is measurement or simulation scaffolding rather than a correctness suite, add it to "
        "adaptation.json `ungated_test_dirs` with a written rationale. Blanket-disable with "
        "HARNESS_ALLOW_UNGATED_TEST_DIR=1.",
        file=sys.stderr,
    )


def standalone():
    if os.environ.get("HARNESS_ALLOW_UNGATED_TEST_DIR"):
        print("[test-suite-gate-coverage-guard] SKIPPED - HARNESS_ALLOW_UNGATED_TEST_DIR is set.")
        return 0
    findings = find_violations()
    if not findings:
        excluded = ", ".join(sorted(excluded_dirs())) or "none"
        print(
            "[test-suite-gate-coverage-guard] OK - every runnable [TestSuite] is under a gated "
            f"prefix; sanctioned exclusions: {excluded}."
        )
        return 0
    report(findings)
    return 1


def main():
    global REPO
    repo = repo_arg(sys.argv)
    if repo:
        REPO = repo
    return standalone()


if __name__ == "__main__":
    sys.exit(main())
