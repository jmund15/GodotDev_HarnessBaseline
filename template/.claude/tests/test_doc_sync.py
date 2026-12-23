#!/usr/bin/env python3
"""Proof of `tools/doc_sync.py`: which pages it calls behind, unread, gone or dead-linked, and which code uncovered.

One planted project holds a submodule and two docs folders, one for each. A wrong answer here is silent: a stale page
read as current sends its reader wrong, and an uncovered system read as covered never gets a page.

    python3 .claude/tests/test_doc_sync.py
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

CLAUDE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLAUDE / "tools"))
import adaptation  # noqa: E402
import doc_sync  # noqa: E402
import vault_read  # noqa: E402

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always", "-c", "commit.gpgsign=false"]
failures = []


def check(name, got, want):
    if got != want:
        failures.append(name)
    print(f"{'ok  ' if got == want else 'FAIL'} {name}" + ("" if got == want else f"\n     got  {got}\n     want {want}"))


def git(repo, *args):
    return subprocess.run([*GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def put(root, files):
    for name, text in files.items():
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())


def commit(repo, files):
    put(repo, files)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "c")
    return git(repo, "rev-parse", "--short=8", "HEAD")


def page(stamp, *sources, body=""):
    head = "type: x\n" + (f"checked_at: {stamp}\n" if stamp else "")
    return f"---\n{head}sources:\n" + "".join(f"  - {s}\n" for s in sources) + f"---\n{body}\n"


def main():
    with tempfile.TemporaryDirectory() as tmp:
        repo, library, vault = Path(tmp, "repo"), Path(tmp, "library"), Path(tmp, "vault")
        for each in (repo, library):
            each.mkdir()
            git(each, "init", "-q", "-b", "main")
        library_old = commit(library, {"Core/Clock.cs": "a\n", "Core/Dice.cs": "a\n"})
        git(repo, "submodule", "add", "-q", str(library), "Lib")
        config = adaptation.adaptation_path(repo / ".claude").relative_to(repo).as_posix()
        old = commit(repo, {
            config: json.dumps({"documentation": {
                "folders": [{"docs": "Game/Docs", "source": ""}, {"docs": "Lib/Docs", "source": "Lib/"}],
                "code": [".cs"], "no_page": {"Vendored/": "someone else's code"}}}),
            "Combat/Hit.cs": "a\n", "Combat/data.tres": "a\n", "Camera/Follow.cs": "a\nb\n", "Sound/Mixer.cs": "a\nb\nc\n",
            "Vendored/Thing.cs": "a\n", "Tests/HitTest.cs": "a\n", "Shop/Till.cs": "a\n", "Shop/Shelf.cs": "a\n",
        })
        commit(library, {"Core/Clock.cs": "b\n"})
        git(repo / "Lib", "pull", "-q", "origin", "main")
        new = commit(repo, {"Combat/Hit.cs": "b\n", "Combat/data.tres": "b\n"})
        put(vault, {
            "Game/Docs/Start Here.md": "[[Combat/Quick Reference\\|Combat]] [[NPC/_Overview|NPCs]]",
            "Game/Docs/Combat/Quick Reference.md": page(old, "Combat/", body="`Hit.cs` uses the Clock. [[../Camera/Quick Reference#Shake|Camera]] [[Design Note]]"),
            "Game/Docs/Combat/Architecture.md": page(new, "Combat/", body="[[../Nowhere/Quick Reference|x]] and `[[in code]]` and `Combat/Gone.cs`"),
            "Game/Docs/Combat/Retrospective.md": page(old, "Combat/Deleted.cs"),
            "Game/Docs/Camera/Quick Reference.md": page(old, "Camera/", "Camera/Shake.cs", body="It follows the wizard."),
            "Game/Docs/Shop/Quick Reference.md": page(old, "Shop/Till.cs", body="The Till, and the Shelf beside it."),
            "Game/Docs/_Hub.md": page(old, "Sound/", body="The Mixer."),
            "Game/Docs/NPC/_Overview.md": page(new, "Combat/"),
            "Game/Docs/NPC/Crab.md": page("", "Combat/"),
            "Game/Docs/Lib.md": page(old, "Lib/Core/Clock.cs", body="Clock"),
            "Game/Docs/Lost.md": page("deadbeef", "Combat/"),
            "Game/Docs/Archived/Old.md": page(old, "Combat/"),
            "Lib/Docs/Clock.md": page(library_old, "Core/Clock.cs"),
            "Lib/Docs/Dice.md": page(library_old, "Core/Dice.cs"),
            "Notes/Design Note.md": "",
        })
        docs = doc_sync.Docs(repo, vault)
        short = lambda p: p.shown.removesuffix(".md")
        behind, unread = docs.behind()
        check("a page is behind when its source changed after its stamp, the library's changes included",
              {short(p): (c, f) for p, c, f in behind},
              {"Game/Docs/Combat/Quick Reference": (1, 2), "Game/Docs/Lib": (1, 1), "Lib/Docs/Clock": (1, 1)})
        check("a page with no stamp, or one this clone lacks, is unread and never current",
              sorted(p for p, _ in unread), ["Game/Docs/Lost.md", "Game/Docs/NPC/Crab.md"])
        check("a source that is gone is named, except in a retrospective",
              [(short(p), s) for p, s in docs.gone()], [("Game/Docs/Camera/Quick Reference", "Camera/Shake.cs")])
        check("code is uncovered when a file has no page listing it, or no page names any of it; a hub covers nothing",
              [(folder, listed, names) for folder, _, listed, _, names in docs.uncovered()],
              [("Sound", False, ["Mixer.cs"]), ("Camera", True, ["Follow.cs"]), ("Shop", False, [])])
        by_key = {short(p): p for p in docs.pages}
        check("a link to a note anywhere in the vault is alive", docs.dead_links(by_key["Game/Docs/Combat/Quick Reference"]), [])
        check("a link to no note is dead, and one shown as code is no link",
              docs.dead_links(by_key["Game/Docs/Combat/Architecture"]), ["../Nowhere/Quick Reference"])
        check("a name in backticks that no file has is named", docs.missing_names(by_key["Game/Docs/Combat/Architecture"]), ["Combat/Gone.cs"])
        check("a file the code extensions leave out still counts as a file", docs.missing_names(by_key["Game/Docs/Combat/Quick Reference"]), [])
        check("the index owes a link to each page but a retrospective and a collection's own pages",
              [short(p) for p in docs.unlisted() if p.shown.startswith("Game/")],
              [f"Game/Docs/{n}" for n in ("Camera/Quick Reference", "Combat/Architecture", "Lib", "Lost", "Shop/Quick Reference", "_Hub")])
        (vault / "Game/Docs/Lost.md").unlink()
        saved, vault_read.dehydrated = vault_read.dehydrated, lambda path: Path(path).name == "Crab.md"
        try:
            check("a page OneDrive has not downloaded is unread, never absent",
                  doc_sync.Docs(repo, vault).behind()[1], [("Game/Docs/NPC/Crab.md", "its file is not on this machine")])
        finally:
            vault_read.dehydrated = saved
    done = subprocess.run([sys.executable, str(CLAUDE / "tools" / "doc_sync.py"), "--line", "--vault", str(CLAUDE / "no such vault")], capture_output=True, text=True)
    check("with no docs folder to read it says unknown and exits 2", (done.returncode, done.stdout.startswith("docs: unknown")), (2, True))
    print("FAILED: " + ", ".join(failures) if failures else "all passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
