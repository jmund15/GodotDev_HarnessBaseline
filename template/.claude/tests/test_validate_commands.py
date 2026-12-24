#!/usr/bin/env python3
"""Proof for scripts/validate_commands.py.

Plants a command tree and runs the checks against it: a template variable counts as injected only when a
declared orchestrator names it, a checklist's counts are read from its file (a `###` subheading or an
unlisted `##` section never feeds a listed one), project names come from the adaptation key, the external-model registry check skips an absent file and fails an unreadable one, and the
fixture checklist selectors accept `I+test`.

    python3 .claude/tests/test_validate_commands.py
"""
import importlib.util
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLAUDE = HERE.parent
FAILURES = []


def check(label, ok, detail=""):
    print("%-4s %s" % ("ok" if ok else "FAIL", label))
    if not ok:
        FAILURES.append(f"{label} :: {detail}")


def load_validator():
    spec = importlib.util.spec_from_file_location("validate_commands_under_test", CLAUDE / "scripts" / "validate_commands.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def variable_checks(vc):
    with tempfile.TemporaryDirectory() as tmp:
        commands = Path(tmp) / "commands"
        write(commands / "agents" / "x_agents.md", "### a\nuse {{FOO}}\n")
        saved = vc.COMMANDS_DIR, vc.AGENTS_DIR, vc._config
        vc.COMMANDS_DIR, vc.AGENTS_DIR = commands, commands / "agents"
        try:
            vc._config = lambda: {"known_injections": {"FOO": ["orch.md"]}}
            write(commands / "orch.md", "nothing here\n")
            out = "\n".join(vc.check_template_variables())
            check("a declared orchestrator that never names the variable fails", out.startswith("[FAIL]") and "FOO" in out, out)
            write(commands / "orch.md", "injects {{FOO}}\n")
            out = "\n".join(vc.check_template_variables())
            check("a declared orchestrator that names the variable passes", out.startswith("[PASS]"), out)
            (commands / "orch.md").unlink()
            out = "\n".join(vc.check_template_variables())
            check("a declared orchestrator that is absent fails", out.startswith("[FAIL]") and "orch.md" in out, out)
            vc._config = lambda: {"known_injections": {}}
            out = "\n".join(vc.check_template_variables())
            check("an undeclared variable fails", out.startswith("[FAIL]") and "no known injection source" in out, out)
            # Built from parts: the baseline sync renders a literal placeholder on every pull.
            placeholders = ["{{" + name + "}}" for name in ("PROJECT_NAME", "VAULT_ROOT")]
            write(commands / "agents" / "x_agents.md", "### a\n%s at %s\n" % tuple(placeholders))
            out = "\n".join(vc.check_template_variables())
            check("a baseline sync placeholder needs no orchestrator", out.startswith("[PASS]"), out)
        finally:
            vc.COMMANDS_DIR, vc.AGENTS_DIR, vc._config = saved


def count_checks(vc):
    """A count is read from the checklist file, so a file that outgrows any old number still passes."""
    sections = ["Compliance (C)", "Design (D)", "Semantics (S)", "Robustness (R)", "Performance (P)", "Intuitiveness (I)"]

    def code_quality(per_section, extra=""):
        body = "# Q\n\n"
        for name in sections:
            body += f"## {name}\n\n" + "".join(f"- [ ] **{name[0]}{i}**\n" for i in range(per_section.get(name, 30))) + "\n"
        return body + extra

    with tempfile.TemporaryDirectory() as tmp:
        checklists = Path(tmp)
        saved = vc.CHECKLISTS_DIR
        vc.CHECKLISTS_DIR = checklists
        try:
            write(checklists / "code_quality.md", code_quality({}))
            write(checklists / "test_quality.md", "# T\n\n" + "".join(f"- [ ] **t{i}**\n" for i in range(40)))
            write(checklists / "code_quality_godot.md", "## Godot Compliance (C)\n\n" + "".join(f"- [ ] **g{i}**\n" for i in range(30)))
            write(checklists / "test_quality_godot.md", "## Godot Quality\n\n" + "".join(f"- [ ] **q{i}**\n" for i in range(30)))
            out = "\n".join(vc.check_checklist_counts())
            check("checklists larger than any old pinned count pass", out.startswith("[PASS]"), out)

            write(checklists / "code_quality.md", code_quality({"Design (D)": 0}))
            out = "\n".join(vc.check_checklist_counts())
            check("a listed section with no item fails and names it", out.startswith("[FAIL]") and "Design (D)" in out, out)

            planted = "# Q\n\n## Design (D)\n\n- [ ] **a**\n\n### Design (D)\n\n- [ ] **b**\n\n## Other\n\n- [ ] **c**\n"
            write(checklists / "code_quality.md", planted)
            out = "\n".join(vc.check_checklist_counts())
            check("an unlisted `##` section's items never feed a listed section, so the listed ones stay empty",
                  out.startswith("[FAIL]") and "Compliance (C)" in out and "Design (D)" not in out, out)

            write(checklists / "code_quality.md", code_quality({}))
            write(checklists / "test_quality.md", "# T\n\nno items\n")
            out = "\n".join(vc.check_checklist_counts())
            check("a test checklist with no item fails", out.startswith("[FAIL]") and "test_quality.md" in out, out)

            write(checklists / "test_quality.md", "# T\n\n- [ ] **t**\n")
            (checklists / "code_quality_godot.md").write_text("# empty companion\n", encoding="utf-8")
            out = "\n".join(vc.check_checklist_counts())
            check("a present companion checklist with no item fails", out.startswith("[FAIL]") and "code_quality_godot.md" in out, out)
            (checklists / "code_quality_godot.md").unlink()
            (checklists / "test_quality_godot.md").unlink()
            out = "\n".join(vc.check_checklist_counts())
            check("an absent companion is not checked", out.startswith("[PASS]"), out)
        finally:
            vc.CHECKLISTS_DIR = saved


def config_checks(vc):
    """Project names live in the adaptation key `command_validation`, never in the script."""
    with tempfile.TemporaryDirectory() as tmp:
        commands = Path(tmp) / "commands"
        write(commands / "agents" / "x_agents.md", "### zz-one\nuse {{FOO}}\n")
        write(commands / "orch.md", "injects {{FOO}} and zz-one\n")
        saved = vc.COMMANDS_DIR, vc.AGENTS_DIR, vc._config
        vc.COMMANDS_DIR, vc.AGENTS_DIR = commands, commands / "agents"
        try:
            vc._config = lambda: {"known_injections": {"FOO": ["orch.md"]}, "agent_sources": {"x_agents.md": ["orch.md"]},
                                  "orchestrators": ["orch.md"], "agent_models": {}, "agent_prefixes": ["zz"]}
            check("a configured injector passes", "\n".join(vc.check_template_variables()).startswith("[PASS]"))
            out = "\n".join(vc.check_agent_names())
            check("a configured agent prefix and source are honoured", out.startswith("[PASS]") and "1/1" in out, out)
            vc._config = lambda: {"known_injections": {}, "agent_sources": {}, "orchestrators": [], "agent_models": {}, "agent_prefixes": []}
            check("a variable absent from the configuration fails",
                  "\n".join(vc.check_template_variables()).startswith("[FAIL]"))
        finally:
            vc.COMMANDS_DIR, vc.AGENTS_DIR, vc._config = saved
    real = vc._config()
    check("the configuration names the audit agents, each with a model and a template",
          "sa-design-semantics" in real["agent_models"] and all(len(v) == 2 for v in real["agent_models"].values()), str(real)[:200])


def shipped_tree_checks(vc):
    saved = vc.COMMANDS_DIR, vc.AGENTS_DIR, vc.CHECKLISTS_DIR
    vc.COMMANDS_DIR = CLAUDE / "commands"
    vc.AGENTS_DIR = vc.COMMANDS_DIR / "agents"
    vc.CHECKLISTS_DIR = vc.COMMANDS_DIR / "checklists"
    try:
        out = "\n".join(vc.check_template_variables())
        check("the shipped templates' variables all have a named injector", out.startswith("[PASS]"), out)
        out = "\n".join(vc.check_agent_names())
        check("each shipped seat is named by a file that chooses seats", out.startswith("[PASS]"), out)
        out = "\n".join(vc.check_checklist_counts())
        check("the shipped checklist counts match the checklist files", out.startswith("[PASS]"), out)
    finally:
        vc.COMMANDS_DIR, vc.AGENTS_DIR, vc.CHECKLISTS_DIR = saved


def reference_checks(vc):
    with tempfile.TemporaryDirectory() as tmp:
        commands = Path(tmp) / "commands"
        write(commands / "here.md", "# Here\n\n## Kept rule\n")
        saved = vc.COMMANDS_DIR
        vc.COMMANDS_DIR = commands
        try:
            write(commands / "a.md", "[ok](here.md) [ok](here.md#kept-rule)\n")
            out = "\n".join(vc.check_file_references())
            check("a link to a present file passes, with or without an anchor", out.startswith("[PASS]"), out)
            write(commands / "a.md", "[gone](gone.md#some-rule)\n")
            out = "\n".join(vc.check_file_references())
            check("an anchored link to an absent file fails", out.startswith("[FAIL]") and "gone.md" in out, out)
            write(commands / "a.md", "[gone](gone.md)\n")
            out = "\n".join(vc.check_file_references())
            check("a bare link to an absent file fails", out.startswith("[FAIL]") and "gone.md" in out, out)
        finally:
            vc.COMMANDS_DIR = saved
    for label, run in (("links", vc.check_file_references), ("template variables", vc.check_template_variables)):
        out = "\n".join(run())
        check(f"the shipped command tree's {label} pass", out.startswith("[PASS]"), out)


def registry_checks(vc):
    check("the registry check exists", hasattr(vc, "check_external_model_registry"))
    if not hasattr(vc, "check_external_model_registry"):
        return
    check("the registry check runs with the others", vc.check_external_model_registry in vc.main.__code__.co_consts
          or "check_external_model_registry" in vc.main.__code__.co_names)
    saved = vc.REGISTRY_FILE, vc.TOOLS_DIR
    vc.TOOLS_DIR = CLAUDE / "tools"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            vc.REGISTRY_FILE = Path(tmp) / "absent.json"
            check("an absent registry is skipped", vc.check_external_model_registry() == [])
            broken = Path(tmp) / "external_models.json"
            broken.write_text("{ not json", encoding="utf-8")
            vc.REGISTRY_FILE = broken
            out = "\n".join(vc.check_external_model_registry())
            check("an unreadable registry fails", out.startswith("[FAIL]"), out)
        shipped = CLAUDE / "reference" / "external_models.json"
        if shipped.is_file():
            vc.REGISTRY_FILE = shipped
            out = "\n".join(vc.check_external_model_registry())
            check("the shipped registry passes", out.startswith("[PASS]"), out)
    finally:
        vc.REGISTRY_FILE, vc.TOOLS_DIR = saved


def main():
    vc = load_validator()
    variable_checks(vc)
    count_checks(vc)
    config_checks(vc)
    shipped_tree_checks(vc)
    reference_checks(vc)
    registry_checks(vc)
    check("the fixture selector `I+test` is valid", "I+test" in vc.VALID_CHECKLIST_SECTIONS)
    if FAILURES:
        print(f"\n{len(FAILURES)} failure(s)")
        for f in FAILURES:
            print("  " + f[:300])
        return 1
    print("\nall ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
