#!/usr/bin/env python3
"""Proof of `tools/doc_sync.py`: which pages it calls behind, unread, gone or dead-linked, and which code uncovered.

One planted project holds a submodule and two docs folders, one for each, and sits one level below its git toplevel. A
wrong answer here is silent: a stale page read as current sends its reader wrong, and an uncovered system read as
covered never gets a page.

    python3 .claude/tests/test_doc_sync.py
"""
import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

CLAUDE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CLAUDE / "tools"))
import adaptation  # noqa: E402
import doc_sync  # noqa: E402
import vault_read  # noqa: E402
import _scan_fixtures as fx  # noqa: E402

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


def printed(repo, vault, *args):
    """(exit code, output) of the command line over the planted project."""
    saved, doc_sync.REPO, out = doc_sync.REPO, repo, io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            code = doc_sync.main([*args, "--vault", str(vault)])
    finally:
        doc_sync.REPO = saved
    return code, out.getvalue()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        top, library, vault = Path(tmp, "top"), Path(tmp, "library"), Path(tmp, "vault")
        repo = top / "project"
        for each in (top, library):
            each.mkdir()
            git(each, "init", "-q", "-b", "main")
        repo.mkdir()
        library_old = commit(library, {"Core/Clock.cs": "a\n", "Core/Dice.cs": "a\n"})
        git(top, "submodule", "add", "-q", library.as_uri(), "project/Lib")
        config = adaptation.adaptation_path(repo / ".claude").relative_to(repo).as_posix()
        old = commit(repo, {
            config: json.dumps({"documentation": {
                "folders": [{"docs": "Game/Docs", "source": ""}, {"docs": "Lib/Docs", "source": "Lib/"}],
                "code": [".cs"], "no_page": {"Vendored/": "someone else's code"}}}),
            "Combat/Hit.cs": "a\n", "Combat/data.tres": "a\n", "Camera/Follow.cs": "a\nb\n", "Sound/Mixer.cs": "a\nb\nc\n",
            "Vendored/Thing.cs": "a\n", "Tests/HitTest.cs": "a\n", "Shop/Till.cs": "a\n", "Shop/Shelf.cs": "a\n",
            "Audio/Old/Horn.cs": "horn\n", "Audio/Old/Drum.cs": "drum\n", "Arena/Ring.cs": "ring\n",
        })
        commit(library, {"Core/Clock.cs": "b\n"})
        git(repo / "Lib", "pull", "-q", "origin", "main")
        (repo / "Audio/New").mkdir()
        git(repo, "mv", "Audio/Old/Horn.cs", "Audio/New/Horn.cs")
        new = commit(repo, {"Combat/Hit.cs": "b\n", "Combat/data.tres": "b\n"})
        put(vault, {
            "Game/Docs/Start Here.md": "[[Combat/Quick Reference\\|Combat]] [[NPC/_Overview|NPCs]] [[Game/Docs/Audio|Audio]]",
            "Game/Docs/Combat/Quick Reference.md": page(old, "Combat/", body="`Hit.cs` uses the Clock. [[../Camera/Quick Reference#Shake|Camera]] [[Design Note]] ![[map.png]]"),
            "Game/Docs/Combat/Architecture.md": page(new, "Combat/", body="[[../Nowhere/Quick Reference|x]] and `[[in code]]` and `Combat/Gone.cs`"),
            "Game/Docs/Combat/Retrospective.md": page(old, "Combat/Deleted.cs", "Arena/", body="The Ring came first."),
            "Game/Docs/Audio.md": page(old, "Audio/Old/", body="The Horn and the Drum."),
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
            "Notes/Design Note.md": "", "Notes/map.png": "",
        })
        docs = doc_sync.Docs(repo, vault)
        short = lambda p: p.shown.removesuffix(".md")
        behind, unread = docs.behind()
        check("a page is behind when its source changed or moved away after its stamp, the library's changes included",
              {short(p): (c, f) for p, c, f in behind},
              {"Game/Docs/Combat/Quick Reference": (1, 2), "Game/Docs/Lib": (1, 1), "Lib/Docs/Clock": (1, 1), "Game/Docs/Audio": (1, 1)})
        check("a page with no stamp, or one this clone lacks, is unread and never current",
              sorted(p for p, _ in unread), ["Game/Docs/Lost.md", "Game/Docs/NPC/Crab.md"])
        check("a source that is gone is named, except in a retrospective",
              [(short(p), s) for p, s in docs.gone()], [("Game/Docs/Camera/Quick Reference", "Camera/Shake.cs")])
        check("code is uncovered when a file has no page listing it, or no page names any of it; a hub and a retrospective cover nothing",
              [(folder, listed, names) for folder, _, listed, _, names in docs.uncovered()],
              [("Sound", False, ["Mixer.cs"]), ("Camera", True, ["Follow.cs"]), ("Shop", False, []), ("Arena", False, ["Ring.cs"]),
               ("Audio/New", False, [])])
        by_key = {short(p): p for p in docs.pages}
        check("a link to a note or an attachment anywhere in the vault is alive", docs.dead_links(by_key["Game/Docs/Combat/Quick Reference"]), [])
        check("a link to no note is dead, and one shown as code is no link",
              docs.dead_links(by_key["Game/Docs/Combat/Architecture"]), ["../Nowhere/Quick Reference"])
        check("a name in backticks that no file has is named", docs.missing_names(by_key["Game/Docs/Combat/Architecture"]), ["Combat/Gone.cs"])
        check("a file the code extensions leave out still counts as a file", docs.missing_names(by_key["Game/Docs/Combat/Quick Reference"]), [])
        check("the index owes a link to each page but a retrospective and a collection's own pages",
              [short(p) for p in docs.unlisted() if p.shown.startswith("Game/")],
              [f"Game/Docs/{n}" for n in ("Camera/Quick Reference", "Combat/Architecture", "Lib", "Lost", "Shop/Quick Reference", "_Hub")])
        code, text = printed(repo, vault)
        blocks = {b.split(" (")[0].split(":")[0]: b for b in text.split("\n\n")}
        named = blocks.get("listed, never named", "")
        check("the listing keeps a folder a page lists but never names apart from one no page lists",
              (code, "Sound" in blocks["no page"], "Camera" in blocks["no page"], "Camera" in named), (0, True, False, True))
        code, text = printed(repo, vault, "--page", str(vault / "Game/Docs/Combat/Architecture.md"))
        check("a page kept anywhere is checked by itself", (code, "../Nowhere/Quick Reference" in text, "Combat/Gone.cs" in text), (0, True, True))
        code, text = printed(repo, vault, "--line")
        check("the one line counts pages behind, pages it cannot compare and folders no page lists",
              (code, [int(n) for n in re.findall(r"\d+", text)]), (0, [4, len(docs.pages), 2, 4]))
        (vault / "Lib/Docs").rename(vault / "Lib/Away")
        check("a docs folder that is not there is said", "Lib/Docs" in printed(repo, vault, "--line")[1], True)
        (vault / "Lib/Away").rename(vault / "Lib/Docs")

        shallow, bare = Path(tmp, "shallow"), Path(tmp, "bare")
        git(tmp, "clone", "-q", "--recurse-submodules", "--shallow-submodules", top.as_uri(), str(shallow))
        git(tmp, "clone", "-q", top.as_uri(), str(bare))
        for name, clone in (("whose history is cut short", shallow), ("that is not checked out", bare)):
            there = doc_sync.Docs(clone / "project", vault)
            late, cannot = there.behind()
            late, cannot = {short(p) for p, _, _ in late}, dict(cannot)
            check(f"a page about a submodule {name} is unread, and a page about the project still compares",
                  ("Game/Docs/Lib.md" in cannot, "Lib/Docs/Clock.md" in cannot, "Game/Docs/Combat/Quick Reference" in late), (True, True, True))
            check(f"a source in a submodule {name} is not called gone", [s for _, s in there.gone()], ["Camera/Shake.cs"])
        path = adaptation.adaptation_path(bare / "project" / ".claude")
        path.write_bytes(path.read_bytes().replace(b'"source": "Lib/"', b'"source": "Libb/"'))
        check("a docs folder set to a submodule that does not exist is refused", printed(bare / "project", vault, "--line")[0], 2)
        path.write_bytes(b"{}")
        put(bare / "project", {".claude/baseline.lock.json": json.dumps({"substitutions": {fx.placeholder("PROJECT_NAME"): "Game"}})})
        check("with nothing configured, the docs are one folder that covers the whole project",
              [(Path(row["docs"]).name, row["source"]) for row in doc_sync.config(bare / "project")["folders"]], [("Documentation", "")])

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
