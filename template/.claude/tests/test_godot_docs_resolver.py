"""Proof for fetch_source.d/godot_docs.sh: which docs.godotengine.org URLs the version-pinned cache answers.
A copy of the resolver runs over a planted cache. Exit 0 with an OK row is a cache answer, 2 hands the URL to the
network and 1 refuses it. A URL naming another release must reach the network, because the cached page is the wrong
version for it and nothing downstream would say so. No network."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _sidecar_launch import launch_env, run_bash  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / ".claude" / "scripts" / "fetch_source.d" / "godot_docs.sh"
SITE = "https://docs.godotengine.org/en/"
GUIDE = "tutorials/navigation/navigation_using_navigationmeshes"
CLASS_NAMED_GUIDE = "engine_details/architecture/inheritance_class_tree"


def contract(temp_root):
    repo = Path(temp_root) / "repo"
    resolver = repo / ".claude" / "scripts" / "fetch_source.d" / "godot_docs.sh"
    resolver.parent.mkdir(parents=True)
    shutil.copyfile(SOURCE, resolver)
    cache = repo / ".claude" / "cache" / "godot-docs"
    guide = cache / "guides" / (GUIDE + ".rst")
    named = cache / "guides" / (CLASS_NAMED_GUIDE + ".rst")
    node = cache / "doc" / "classes" / "Node.xml"
    for path, text in ((cache / ".stamp", "4.7.1\n"), (guide, "guide\n"), (named, "guide\n"), (node, "<class/>\n"),
                       (node.with_name("Tree.xml"), "<class/>\n"), (node.with_name("@GlobalScope.xml"), "<class/>\n")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    env = launch_env(temp_root)

    def answer(url, script=resolver):
        run = run_bash(script, repo, env, [url])
        fields = run.stdout.rstrip("\n").split("\t")
        return run.returncode, Path(fields[3]).resolve() if fields[0] == "OK" else None

    cases = [
        ("a guide under a moving alias reads the pin", SITE + f"stable/{GUIDE}.html", (0, guide.resolve())),
        ("a guide at the pinned minor release", SITE + f"4.7/{GUIDE}.html", (0, guide.resolve())),
        ("a guide URL with a fragment", SITE + f"stable/{GUIDE}.html#baking", (0, guide.resolve())),
        ("a guide of another release goes to the network", SITE + f"4.4/{GUIDE}.html", (2, None)),
        ("a guide of the development branch goes to the network", SITE + f"latest/{GUIDE}.html", (2, None)),
        ("a guide the cache lacks goes to the network", SITE + "stable/tutorials/absent.html", (2, None)),
        ("a guide named like a class page", SITE + f"stable/{CLASS_NAMED_GUIDE}.html", (0, named.resolve())),
        ("a class page", SITE + "stable/classes/class_node.html", (0, node.resolve())),
        ("a class page whose name holds @", SITE + "stable/classes/class_@globalscope.html",
         (0, node.with_name("@GlobalScope.xml").resolve())),
        ("the same name as a browser copies it", SITE + "stable/classes/class_%40globalscope.html",
         (0, node.with_name("@GlobalScope.xml").resolve())),
        ("a class page at the pinned minor release", SITE + "4.7/classes/class_node.html", (0, node.resolve())),
        ("a class page of another release goes to the network", SITE + "4.4/classes/class_node.html", (2, None)),
        ("a class page of the development branch goes to the network", SITE + "latest/classes/class_node.html", (2, None)),
        ("a class the cache lacks is refused", SITE + "stable/classes/class_absent.html", (1, None)),
        ("another site", "https://example.invalid/tutorials/x.html", (2, None)),
    ]
    wrong = [(label, got, want) for label, url, want in cases if (got := answer(url)) != want]
    assert not wrong, wrong

    # The cache is gitignored, so a linked worktree has none until it builds one; it reads the main checkout's.
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for args in (["init", "-q"], ["add", ".claude/scripts"], ["commit", "-q", "-m", "x"], ["worktree", "add", "-q", "../lane"]):
        subprocess.run(git + args, check=True, capture_output=True)
    lane = repo.parent / "lane" / resolver.relative_to(repo)
    assert answer(SITE + f"stable/{GUIDE}.html", lane) == (0, guide.resolve())

    # A harness kept below the repository's top folder: the main checkout's copy sits at the same depth.
    top = Path(temp_root) / "nested"
    shutil.copytree(repo / ".claude", top / "template" / ".claude")
    git = ["git", "-C", str(top), *git[3:]]
    for args in (["init", "-q"], ["add", "template/.claude/scripts"], ["commit", "-q", "-m", "x"],
                 ["worktree", "add", "-q", "../nested_lane"]):
        subprocess.run(git + args, check=True, capture_output=True)
    lane = Path(temp_root) / "nested_lane" / "template" / resolver.relative_to(repo)
    assert answer(SITE + f"stable/{GUIDE}.html", lane) == (0, (top / "template" / guide.relative_to(repo)).resolve())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="godot_docs_resolver_") as tmp:
        contract(tmp)
    print("ok godot_docs.sh resolver")
