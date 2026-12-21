"""Proof for tools/drift_scan.py: a removed string literal that a consumer file still holds is reported.

Fixtures are git repos under the system temp directory: one built base repository, copied per case.

    python3 .claude/tests/test_drift_scan.py
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

from _hook_call import copy_repo  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.abspath(os.path.join(HERE, "..", "tools", "drift_scan.py"))
ADAPT = ".claude/skills/project_subsystems/adaptation.json"
CFG = {"sources": ["src/**"], "consumers": ["e2e/**"], "min_length": 4, "ignore": ["^data-"]}


def _rm(path):
    def _onerror(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=_onerror)


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", check=True).stdout


def write(repo, rel, text):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


TEMPLATE = "_template"


def build_template(tmp):
    """The one repository every case copies: CFG, SRC and SPEC committed on main, HEAD on work."""
    repo = os.path.join(tmp, TEMPLATE)
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    write(repo, ADAPT, json.dumps({"drift_scan": CFG}))
    write(repo, "src/Page.tsx", SRC)
    write(repo, "e2e/page.spec.ts", SPEC)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "work")
    return repo


def mkrepo(tmp, name, cfg, src, spec):
    """A case's repo: a copy of the built template (`_hook_call.copy_repo`). A case whose base differs from the
    template's rewrites that one base commit on its copy, so main and work hold the case's own base."""
    repo = os.path.join(tmp, name)
    copy_repo(os.path.join(tmp, TEMPLATE), repo)
    if (cfg, src, spec) != (CFG, SRC, SPEC):
        if cfg is None:
            os.remove(os.path.join(repo, ADAPT))
        else:
            write(repo, ADAPT, json.dumps({"drift_scan": cfg}))
        write(repo, "src/Page.tsx", src)
        write(repo, "e2e/page.spec.ts", spec)
        git(repo, "commit", "-q", "-a", "--amend", "-m", "base")
        git(repo, "branch", "-f", "main", "HEAD")
    return repo


def run(repo, *args):
    r = subprocess.run([sys.executable, TOOL, "--repo", repo, *args], capture_output=True, text=True, encoding="utf-8")
    return r.returncode, r.stdout + r.stderr


def places(out, text):
    """[(consumer file, line)] a `drift:` entry for the literal `text` lists after `still in`."""
    found = []
    for row in out.splitlines():
        if row.startswith('drift: "%s" left ' % text):
            for ref in row.split("still in ", 1)[1].split():
                path, nums = ref.rsplit(":", 1)
                found += [(path, int(n)) for n in nums.split(",")]
    return sorted(found)


def entries(out, text):
    """The `drift:` rows printed for the literal `text`."""
    return [row for row in out.splitlines() if row.startswith('drift: "%s" left ' % text)]


SRC = '<button aria-label="Add key">Add key</button>\nconst x = "ab";\nconst y = "data-old";\nconst k = \'Keep label\';\n'
SPEC = "await page.getByRole('button', { name: 'Add key' }).click();\nawait x('ab'); x('data-old'); x('Keep label');\n"


def main():
    tmp = tempfile.mkdtemp(prefix="drift_scan_")
    cases = []
    try:
        build_template(tmp)
        repo = mkrepo(tmp, "a", CFG, SRC, SPEC)
        write(repo, "src/Page.tsx", '<button aria-label="New key">New key</button>\nconst x = "cd";\nconst y = "data-new";\nconst k = \'Keep label\';\n')
        git(repo, "commit", "-q", "-am", "rename")
        code, out = run(repo)
        cases.append(("renamed label still in a consumer is reported",
                      code == 1 and 'drift: "Add key" left src/Page.tsx; still in e2e/page.spec.ts:1' in out))
        cases.append(("summary line printed", "drift_scan: 1 literal" in out))
        cases.append(("label kept in the added lines is not reported", "Keep label" not in out))
        cases.append(("literal shorter than min_length is not reported", '"ab"' not in out))
        cases.append(("literal matching ignore is not reported", "data-old" not in out))
        code2, out2 = run(repo, "--paths", "src/Other.tsx")
        cases.append(("--paths limits the sources", code2 == 0 and "drift:" not in out2))
        diff = git(repo, "diff", "main...HEAD")
        write(repo, "scratch.diff", diff)
        code3, out3 = run(repo, "--diff-file", os.path.join(repo, "scratch.diff"))
        cases.append(("--diff-file gives the same report", code3 == 1 and 'drift: "Add key"' in out3))
        write(repo, "e2e/page.spec.ts", "await x('Keep label');\n")
        git(repo, "commit", "-q", "-am", "spec updated")
        code4, out4 = run(repo)
        cases.append(("a consumer that dropped the label is clean", code4 == 0 and "drift:" not in out4))

        # a test file renders nothing, so a literal leaving one is no removal, as a test file is no holder
        repo_t = mkrepo(tmp, "t", CFG, "x\n", "await page.getByText('Pinned words').click();\n")
        write(repo_t, "src/Page.test.ts", "expect(render()).toContain('Pinned words');\n")
        git(repo_t, "add", "-A")
        git(repo_t, "commit", "-q", "-m", "test")
        git(repo_t, "branch", "-f", "main", "HEAD")
        write(repo_t, "src/Page.test.ts", "expect(render()).toContain('Other words');\n")
        git(repo_t, "commit", "-q", "-am", "test changed")
        code_t, out_t = run(repo_t)
        cases.append(("a literal that only left a test file is not a hit", code_t == 0 and "drift:" not in out_t))

        repo3 = mkrepo(tmp, "c", CFG, "const a = 'Item';\n", "")
        write(repo3, "e2e/page.spec.ts",
              "x('Items'); x('Item list'); y(`Item force`);\n"
              "x(\"Item\");\n"
              "x(`Item`);\n"
              "x(/Item/i);\n"
              "x(/^Item$/);\n"
              "x('Item ');\n")
        git(repo3, "add", "-A")
        git(repo3, "commit", "-q", "-m", "spec")
        write(repo3, "src/Page.tsx", "const a = 'Job';\n")
        git(repo3, "commit", "-q", "-am", "rename")
        code7, out7 = run(repo3)
        cases.append(("a longer quoted string holding the literal is not a hit", ("e2e/page.spec.ts", 1) not in places(out7, "Item")))
        cases.append(("a double-quoted, backtick and regex literal that is the whole text each hit",
                      places(out7, "Item") == [("e2e/page.spec.ts", n) for n in (2, 3, 4, 5, 6)]))
        cases.append(("one entry per removed literal lists every consumer line it still hits", len(entries(out7, "Item")) == 1))
        cases.append(("the summary counts only the whole-string lines", "5 consumer line(s)" in out7))

        # a literal one untouched source file still renders is moved, not removed
        repo4 = mkrepo(tmp, "d", CFG, "x\n", "")
        write(repo4, "src/ui/Header.tsx", "<button aria-label={`Go to ${p}`} />;\n<List label=\"Open elsewhere\" />;\n")
        write(repo4, "src/features/Crumbs.tsx", 'return <Breadcrumb crumbs={crumbs} label="Open elsewhere" />;\n')
        write(repo4, "e2e/view.spec.ts",
              'await page.getByRole("navigation", { name: "Open elsewhere" }).last().click();\n'
              'await page.getByRole("navigation", { name: "Open elsewhere" }).first().click();\n')
        git(repo4, "add", "-A")
        git(repo4, "commit", "-q", "-m", "header")
        git(repo4, "branch", "-f", "main", "HEAD")
        write(repo4, "src/ui/Header.tsx", "<button aria-label={`Go to ${p}`} />;\n")
        git(repo4, "commit", "-q", "-am", "drop the list")
        code8, out8 = run(repo4)
        cases.append(("a literal one untouched source file still holds is not a hit, and the note names that file",
                      code8 == 0 and "drift:" not in out8 and "src/features/Crumbs.tsx" in out8
                      and "2 consumer line(s) not listed" in out8))

        # the diff moved the literal into another source file, which sits among many that hold it
        repo5 = mkrepo(tmp, "e", CFG, "x\n", "")
        write(repo5, "src/features/Steps.tsx", '<NotesField value={v} />\nconst n = "Notes";\n')
        for n in ("Chips", "Picker", "Paper"):
            write(repo5, "src/features/%s.tsx" % n, '<Field label="Notes" />\n')
        write(repo5, "e2e/notes.spec.ts", 'const notes = row.getByRole("list", { name: "Notes", exact: true });\n')
        git(repo5, "add", "-A")
        git(repo5, "commit", "-q", "-m", "notes")
        git(repo5, "branch", "-f", "main", "HEAD")
        write(repo5, "src/features/Steps.tsx", '<NotesField value={v} />\n')
        write(repo5, "src/features/Fields.tsx", 'export function NotesField({ label = "Notes", value }) {}\n')
        git(repo5, "add", "-A")
        git(repo5, "commit", "-q", "-m", "move the word into a shared field")
        code9, out9 = run(repo5)
        cases.append(("a literal the diff added to another source file is not a hit, and the note names that file",
                      code9 == 0 and "drift:" not in out9 and "src/features/Fields.tsx" in out9))

        # a common word the diff did not move, held by two untouched files, or only by a test file, stays a hit
        repo6 = mkrepo(tmp, "f", CFG, "<b>Save</b><b>Done</b>\n", "")
        write(repo6, "src/A.tsx", "<b>Save</b>\n")
        write(repo6, "src/B.tsx", "<b>Save</b>\n")
        write(repo6, "src/Page.test.tsx", "x('Done');\n")
        write(repo6, "e2e/page.spec.ts", "x('Save'); x('Done');\n")
        git(repo6, "add", "-A")
        git(repo6, "commit", "-q", "-m", "words")
        git(repo6, "branch", "-f", "main", "HEAD")
        write(repo6, "src/Page.tsx", "<b>Trash</b>\n")
        git(repo6, "commit", "-q", "-am", "drop three words")
        code10, out10 = run(repo6)
        cases.append(("a word two other source files hold stays a hit", code10 == 1 and 'drift: "Save" left src/Page.tsx' in out10))
        cases.append(("a word only a test file holds stays a hit",
                      'drift: "Done" left src/Page.tsx' in out10))

        # text inside a code comment renders nothing: a removed comment never counts as removed screen text
        def edited(name, before, after, spec="x('Add key'); x('http://host.test/page'); x('Old note');\n"):
            r = mkrepo(tmp, name, CFG, before, spec)
            write(r, "src/Page.tsx", after)
            git(r, "commit", "-q", "-am", "edit")
            return r

        r1 = edited("m1", "/* the `Add key` button */\nconst a = 1;\n", "const a = 1;\n")
        code11, out11 = run(r1)
        cases.append(("a removed comment-only line naming a word a consumer holds is not a hit",
                      code11 == 0 and "drift:" not in out11))
        r2 = edited("m2", "// the `Add key` button\nconst a = 1;\n", "const a = 1;\n")
        cases.append(("a removed // comment line is not a hit", run(r2)[0] == 0))
        r3 = edited("m3", "const a = 1;\n{/* the `Add key` button */}\n", "const a = 1;\n")
        cases.append(("a removed JSX comment line is not a hit", run(r3)[0] == 0))
        block = "/*\n   note about `Add key` here\n*/\nconst a = 1;\n"
        r4 = edited("m4", block, block.replace("`Add key`", "nothing"))
        code14, out14 = run(r4)
        cases.append(("a removed line inside a block comment whose markers did not change is not a hit (--base)",
                      code14 == 0 and "drift:" not in out14))
        write(r4, "ctx.diff", git(r4, "diff", "-U3", "main...HEAD"))
        code15, out15 = run(r4, "--diff-file", os.path.join(r4, "ctx.diff"))
        cases.append(("--diff-file with the opening marker in context sees the comment too",
                      code15 == 0 and "drift:" not in out15))
        r5 = edited("m5", "const u = \"http://host.test/page\"; // see 'Old note'\n", "const u = 1;\n")
        code16, out16 = run(r5)
        cases.append(("a // inside a string is no comment: the URL string still hits",
                      code16 == 1 and 'drift: "http://host.test/page"' in out16))
        cases.append(("the quoted words of a trailing comment do not hit", "Old note" not in out16))
        r6 = edited("m6", "const k = 'Add key'; /* `Old note` */\n", "const k = 1;\n")
        code17, out17 = run(r6)
        cases.append(("a quoted literal in code still hits beside a comment on its line",
                      code17 == 1 and 'drift: "Add key"' in out17 and "Old note" not in out17))
        r7 = edited("m7", ".a { /* `Add key` */ top: 0; }\n", ".a { top: 0; }\n")
        cases.append(("a removed same-line block comment is not a hit", run(r7)[0] == 0))

        # comment text never keeps or holds a literal either: an added or working-tree comment quoting the word hides nothing
        r8 = edited("m8", "const k = 'Add key';\n", "// was 'Add key'\nconst k = 1;\n")
        code18, out18 = run(r8)
        cases.append(("an added comment quoting the removed word does not keep it", code18 == 1 and 'drift: "Add key"' in out18))
        blk = "/*\n   note\n*/\nconst k = 'Add key';\n"
        r9 = edited("m9", blk, blk.replace("note", "note 'Add key'").replace("'Add key';", "1;"))
        code19, out19 = run(r9)
        cases.append(("an added line inside a block comment whose markers did not change does not keep it",
                      code19 == 1 and 'drift: "Add key"' in out19))
        r10 = mkrepo(tmp, "m10", CFG, "const k = 'Add key';\n", "x('Add key');\n")
        write(r10, "src/Other.tsx", "// the 'Add key' button\nconst z = 1;\n")
        git(r10, "add", "-A")
        git(r10, "commit", "-q", "-m", "other")
        git(r10, "branch", "-f", "main", "HEAD")
        write(r10, "src/Page.tsx", "const k = 1;\n")
        git(r10, "commit", "-q", "-am", "drop")
        code20, out20 = run(r10)
        cases.append(("an untouched file's comment quoting the word does not hold it",
                      code20 == 1 and 'drift: "Add key"' in out20 and "held:" not in out20))
        r11 = edited("m11", "const k = 'Add key';\n", "const k = 1;\n")
        write(r11, "src/Other.tsx", "// the 'Add key' button\nconst z = 1;\n")
        git(r11, "add", "-A")
        git(r11, "commit", "-q", "-m", "comment elsewhere")
        code21, out21 = run(r11)
        cases.append(("another file's added comment quoting the word does not move it",
                      code21 == 1 and 'drift: "Add key"' in out21 and "held:" not in out21))
        r12 = edited("m12", "const k = 'Add key';\n", "const k = 1;\n")
        write(r12, "src/Other.tsx", "const z = 'Add key'; // shown\n")
        git(r12, "add", "-A")
        git(r12, "commit", "-q", "-m", "code elsewhere")
        code22, out22 = run(r12)
        cases.append(("another file's added code literal still moves it", code22 == 0 and "held:" in out22))

        # a locator that matches by substring still finds a string that only gained text around the removed one
        def lines_hit(out, text):
            return [n for _, n in places(out, text)]

        note = "Nothing set yet: it waits for both"
        subspec = (
            'await page.getByText("{0}").click();\n'                                 # 1 substring: still found
            'await page.getByText("{0}", {{ exact: true }}).click();\n'              # 2 exact
            'await expect(box).toHaveText("{0}");\n'                                 # 3 whole text
            'await expect(box).toContainText("{0}");\n'                              # 4 substring
            'await page.getByRole("note", {{\n  name: "{0}",\n  exact: true,\n}}).click();\n'  # 5-8 exact, over lines
            'await page.getByRole("note", {{ name: "{0}" }}).click();\n'             # 9 substring
            'await page.locator("li").filter({{ hasText: "{0}" }}).click();\n'       # 10 substring
            'await helper("{0}");\n').format(note)                                   # 11 a call the scan does not know
        r13 = mkrepo(tmp, "s1", CFG, 'const a = "%s";\n' % note, subspec)
        write(r13, "src/Page.tsx", 'const a = "%s.";\n' % note)
        git(r13, "commit", "-q", "-am", "the string gained a period")
        code23, out23 = run(r13)
        cases.append(("a substring locator still finds a string that gained a period, and an exact, whole-text or unknown use still hits",
                      lines_hit(out23, note) == [2, 3, 6, 11] and code23 == 1))

        r14 = mkrepo(tmp, "s2", CFG, 'const a = "Please save the page now";\n',
                     "x.getByText('Please save the page now');\nawait expect(b).toContainText('Please save the page now');\n")
        write(r14, "src/Other.tsx", 'const b = "PLEASE SAVE THE PAGE NOW or else";\n')
        git(r14, "add", "-A")
        git(r14, "commit", "-q", "-m", "other holds it in capitals")
        git(r14, "branch", "-f", "main", "HEAD")
        write(r14, "src/Page.tsx", "const a = 1;\n")
        git(r14, "commit", "-q", "-am", "dropped")
        cases.append(("getByText matches a longer string without case, and toContainText with it",
                      lines_hit(run(r14)[1], "Please save the page now") == [2]))

        # a longer string in another file holds it for a substring locator, as an equal one does for an exact one
        r16 = mkrepo(tmp, "s4", CFG, 'const a = "%s";\n' % note, 'await page.getByText("%s").click();\n' % note)
        write(r16, "src/Other.tsx", 'const b = "%s, see below";\n' % note)
        git(r16, "add", "-A")
        git(r16, "commit", "-q", "-m", "other holds a longer string")
        git(r16, "branch", "-f", "main", "HEAD")
        write(r16, "src/Page.tsx", "const a = 1;\n")
        git(r16, "commit", "-q", "-am", "dropped")
        code24, out24 = run(r16)
        cases.append(("one other source holding a longer string holds it for a substring locator, and says so",
                      code24 == 0 and "drift:" not in out24 and "src/Other.tsx still holds it" in out24))
        r20 = mkrepo(tmp, "s5", CFG, 'const a = "%s";\n' % note, 'await page.getByText("%s").click();\nawait helper("%s");\n' % (note, note))
        write(r20, "src/Other.tsx", 'const b = "%s, see below";\n' % note)
        write(r20, "src/Third.tsx", 'const c = "%s, again";\n' % note)
        git(r20, "add", "-A")
        git(r20, "commit", "-q", "-m", "two holders")
        git(r20, "branch", "-f", "main", "HEAD")
        write(r20, "src/Page.tsx", "const a = 1;\n")
        git(r20, "commit", "-q", "-am", "dropped")
        cases.append(("two other sources holding a longer string leave every use a hit (a common word)",
                      lines_hit(run(r20)[1], note) == [1, 2]))

        # a longer word that merely contains the literal does not hold it
        r21 = mkrepo(tmp, "s6", CFG, 'const a = "Look";\n', 'await page.getByRole("dialog", { name: "Look" }).click();\n')
        write(r21, "src/Other.tsx", 'const b = "Looking back";\nconst c = "Outlook";\nconst d = "data-look";\nconst e = "./Avatar.look";\n')
        git(r21, "add", "-A")
        git(r21, "commit", "-q", "-m", "other")
        git(r21, "branch", "-f", "main", "HEAD")
        write(r21, "src/Page.tsx", 'const a = "Peek";\n')
        git(r21, "commit", "-q", "-am", "renamed")
        cases.append(("a longer word, an attribute name or a path containing the literal does not hold it for a substring locator",
                      lines_hit(run(r21)[1], "Look") == [1]))
        write(r21, "src/Other.tsx", 'const b = "Look back.";\n')
        git(r21, "commit", "-q", "-am", "a phrase with the word")
        cases.append(("a phrase containing the literal as a word holds it", lines_hit(run(r21)[1], "Look") == []))

        # a regex with no anchor is a substring match; one anchored at an edge needs a string that starts or ends so
        r22 = mkrepo(tmp, "s7", CFG, 'const a = "Save";\n', "sheet(/Save/);\nsheet(/^Save/);\nsheet(/Save$/);\nsheet(/^Save$/);\n")
        write(r22, "src/Other.tsx", 'const b = "Please Save now";\n')
        git(r22, "add", "-A")
        git(r22, "commit", "-q", "-m", "other")
        git(r22, "branch", "-f", "main", "HEAD")
        write(r22, "src/Page.tsx", 'const a = "Keep";\n')
        git(r22, "commit", "-q", "-am", "renamed")
        cases.append(("only a regex with no anchor is held by a string that contains the literal",
                      lines_hit(run(r22)[1], "Save") == [2, 3, 4]))

        # a string the source file still holds on an unchanged line is not removed
        r18 = mkrepo(tmp, "k1", CFG, 'const a = "Keep me here";\nconst b = "Keep me here";\n', "x('Keep me here');\n")
        write(r18, "src/Page.tsx", 'const a = 1;\nconst b = "Keep me here";\n')
        git(r18, "commit", "-q", "-am", "one use left")
        cases.append(("a literal the same file still holds on another line is not a hit", run(r18)[0] == 0))

        # a locator that reads one attribute is held by the one source that holds the word in that attribute
        r17 = mkrepo(tmp, "a1", CFG, 'export const ROW = { labels: "Label" };\n', "")
        write(r17, "src/Field.tsx", '<input aria-label="Label" />\n')
        write(r17, "src/Sheet.tsx", '<Field label="Label" />\n')
        write(r17, "src/Chips.tsx", '<Chip words="Label" />\n')
        write(r17, "e2e/page.spec.ts",
              'row.getByLabel("Label", { exact: true });\n'            # 1 attribute form: held by Field.tsx
              'row.getByLabel(\n  "Label",\n  { exact: true });\n'      # 2-4 the same over lines
              'row.getByText("Label");\n'                              # 5 text: three holders, a common word
              'row.getByPlaceholder("Label");\n')                      # 6 no placeholder holds it
        git(r17, "add", "-A")
        git(r17, "commit", "-q", "-m", "holders")
        git(r17, "branch", "-f", "main", "HEAD")
        write(r17, "src/Page.tsx", 'export const ROW = { labels: "Tags" };\n')
        git(r17, "commit", "-q", "-am", "plural")
        code26, out26 = run(r17)
        cases.append(("getByLabel is held by the one source that has the word as an aria-label, though three hold it as text",
                      lines_hit(out26, "Label") == [5, 6] and "src/Field.tsx still holds it" in out26))
        # template case: a literal turned into a template whose interpolated default renders the same words is not removed
        tmpl_src = ('export function NewLine({ noun = "entry" }: { noun?: string }) {\n'
                    '  return <input aria-label="New entry" placeholder="Name the entry" />;\n'
                    '}\n')
        tmpl_new = ('export function NewLine({ noun = "entry" }: { noun?: string }) {\n'
                    '  return <input aria-label={`New ${noun}`} placeholder={`Name the ${noun}`} />;\n'
                    '}\n')
        r30 = mkrepo(tmp, "t1", CFG, tmpl_src, 'page.getByRole("textbox", { name: "New entry", exact: true });\n')
        write(r30, "src/Page.tsx", tmpl_new)
        git(r30, "commit", "-q", "-am", "template with default")
        code30, out30 = run(r30)
        cases.append(("a removed literal the template's default still renders is not a hit",
                      code30 == 0 and "drift:" not in out30))

        # the other direction: a removed template still names the rendered string a consumer expects
        tpl_old = 'const opts = { text: `Made “${name}” and put it on this page.` };\n'
        tpl_new = 'const opts = { text: `Made “${name}” and picked it.` };\n'
        rtpl = mkrepo(tmp, "t2", CFG, tpl_old,
                     'await expect(editor.getByRole("status").filter({ hasText: "Made “Sample pass” and put it on this page." })).toBeVisible();\n')
        write(rtpl, "src/Page.tsx", tpl_new)
        git(rtpl, "commit", "-q", "-am", "status words")
        code31, out31 = run(rtpl)
        cases.append(("a removed template matches a consumer string its old shape rendered",
                      code31 == 1 and any(l.startswith("drift:") and l.endswith("e2e/page.spec.ts:1") for l in out31.splitlines())))

        # a template whose resolved default renders the same prefix keeps a consumer's concrete name
        name_old = ('export function Line({ noun = "entry" }: { noun?: string }) {\n'
                    '  return <input aria-label={`Entry name: ${row.name}`} />;\n'
                    '}\n')
        name_new = ('export function Line({ noun = "entry" }: { noun?: string }) {\n'
                    '  return <input aria-label={`${noun[0].toUpperCase()}${noun.slice(1)} name: ${row.name}`} />;\n'
                    '}\n')
        r33 = mkrepo(tmp, "t3", CFG, name_old, 'editor.getByRole("textbox", { name: "Entry name: Draft", exact: true });\n')
        write(r33, "src/Page.tsx", name_new)
        git(r33, "commit", "-q", "-am", "name template")
        code33, out33 = run(r33)
        cases.append(("a template whose default renders the same prefix is not a hit", code33 == 0 and "drift:" not in out33))

        # a common word: no count of holders or consumer files rules on it, so every consumer line stays a hit, in one entry
        base_common = '<Panel id="defaults"><Button>Change</Button></Panel>\n'
        new_common = '<Panel id="defaults"><Button>Choose</Button></Panel>\n'
        r34 = mkrepo(tmp, "c1", CFG, base_common, "")
        write(r34, "src/Other.tsx", "<Button>Change</Button>\n")
        write(r34, "src/Third.tsx", "<Button>Change</Button>\n")
        write(r34, "e2e/one.spec.ts", 'page.getByRole("button", { name: "Change", exact: true }).click();\n')
        write(r34, "e2e/two.spec.ts", 'await expect(sheet.getByRole("button", { name: "Change", exact: true })).toBeVisible();\n')
        git(r34, "add", "-A")
        git(r34, "commit", "-q", "-m", "common word")
        git(r34, "branch", "-f", "main", "HEAD")
        write(r34, "src/Page.tsx", new_common)
        git(r34, "commit", "-q", "-am", "drop common word")
        code34, out34 = run(r34)
        cases.append(("a common word named in several consumer files hits on every consumer line",
                      code34 == 1 and places(out34, "Change") == [("e2e/one.spec.ts", 1), ("e2e/two.spec.ts", 1)]))
        cases.append(("the entry for a literal is one row, with its holders and every consumer file:line",
                      len(entries(out34, "Change")) == 1 and "src/Other.tsx" in out34 and "src/Third.tsx" in out34))
        cases.append(("the summary counts the consumer lines", "2 consumer line(s)" in out34))
        write(r34, "e2e/two.spec.ts",
              'await expect(sheet.getByRole("button", { name: "Change", exact: true })).toBeVisible();\n'
              'await row(owner, "defaults").getByRole("button", { name: "Change", exact: true }).click();\n')
        git(r34, "commit", "-q", "-am", "second line in a consumer")
        code35, out35 = run(r34)
        cases.append(("two lines of one consumer file list under one file name",
                      places(out35, "Change") == [("e2e/one.spec.ts", 1), ("e2e/two.spec.ts", 1), ("e2e/two.spec.ts", 2)]
                      and len(entries(out35, "Change")) == 1))

        # a template that renders more variants than the old caps (32 in one product, 16 through an alias) all still hit
        funcs = "".join('function F%d({ a = "a%d", b = "b%d" }) {}\n' % (i, i, i) for i in range(10))
        both = "".join('x("a%d b%d item");\n' % (i, j) for i in range(10) for j in range(10))
        r37 = mkrepo(tmp, "v2", CFG, funcs + "const out = `${a + ' ' + b} item`;\n", "")
        write(r37, "e2e/page.spec.ts", both)
        git(r37, "add", "-A")
        git(r37, "commit", "-q", "-m", "variants")
        git(r37, "branch", "-f", "main", "HEAD")
        write(r37, "src/Page.tsx", funcs + "const out = 1;\n")
        git(r37, "commit", "-q", "-am", "drop the template")
        code37, out37 = run(r37)
        cases.append(("a concatenation of two names bound ten ways each hits on every one of its hundred variants",
                      len(places(out37, "${a + ' ' + b} item")) == 100))
        names = "".join('function G%d({ b = "b%d" }) {}\n' % (i, i) for i in range(20))
        alias = names + 'function K({ a = "z" }) {}\nfunction L({ a = b }) {}\n'
        r38 = mkrepo(tmp, "v3", CFG, alias + "const out = `${a} item`;\n", "")
        write(r38, "e2e/page.spec.ts", "".join('x("b%d item");\n' % i for i in range(20)) + 'x("z item");\n')
        git(r38, "add", "-A")
        git(r38, "commit", "-q", "-m", "alias")
        git(r38, "branch", "-f", "main", "HEAD")
        write(r38, "src/Page.tsx", alias)
        git(r38, "commit", "-q", "-am", "drop the template")
        code38, out38 = run(r38)
        cases.append(("a name that takes twenty values through an alias renders all twenty-one variants",
                      len(places(out38, "${a} item")) == 21))
        wide = "".join('function H%d({ a = "a%d", b = "b%d", c = "c%d" }) {}\n' % (i, i, i, i) for i in range(10))
        r39 = mkrepo(tmp, "v4", CFG, wide + "const out = `${a}-${b}-${c} end`;\n", "")
        write(r39, "e2e/page.spec.ts", 'x("a3-b7-c1 end");\n')
        git(r39, "add", "-A")
        git(r39, "commit", "-q", "-m", "wide")
        git(r39, "branch", "-f", "main", "HEAD")
        write(r39, "src/Page.tsx", wide + "const out = 1;\n")
        git(r39, "commit", "-q", "-am", "drop the template")
        cases.append(("a product past the cap reads as a wildcard, so a consumer string it fits still hits",
                      run(r39)[0] == 1))

        # the bound's paths: a string outside the product fits only the wildcard, a name past the bound reads as unknown
        r39b = mkrepo(tmp, "v4b", CFG, wide + "const out = `${a}-${b}-${c} end`;\n", "")
        write(r39b, "e2e/page.spec.ts", 'x("a3-b7-zz end");\n')
        git(r39b, "add", "-A")
        git(r39b, "commit", "-q", "-m", "wide")
        git(r39b, "branch", "-f", "main", "HEAD")
        write(r39b, "src/Page.tsx", wide + "const out = 1;\n")
        git(r39b, "commit", "-q", "-am", "drop the template")
        cases.append(("a string outside a product past the cap hits only through the wildcard", run(r39b)[0] == 1))
        for count, want, label in ((256, 0, "a name bound to exactly the cap is expanded, so a string outside its values is no hit"),
                                   (257, 1, "a name bound to more values than the cap reads as unknown, so any string it fits hits")):
            many = "".join('function N%d({ a = "v%d" }) {}\n' % (i, i) for i in range(count))
            rn = mkrepo(tmp, "n%d" % count, CFG, many + "const out = `${a.slice(0, 1)} item`;\n", "")
            write(rn, "e2e/page.spec.ts", 'x("zzz item");\n')
            git(rn, "add", "-A")
            git(rn, "commit", "-q", "-m", "many")
            git(rn, "branch", "-f", "main", "HEAD")
            write(rn, "src/Page.tsx", many + "const out = 1;\n")
            git(rn, "commit", "-q", "-am", "drop the template")
            cases.append((label, run(rn)[0] == want))

        # an intermediate product past the cap is dropped even when a later step would shrink it (`.slice` keeps one letter)
        pair = "".join('function Q%d({ a = "a%d", b = "b%d" }) {}\n' % (i, i, i) for i in range(20))
        rq = mkrepo(tmp, "q", CFG, pair + "const out = `${`${a}${b}`.slice(0, 1)} item`;\n", "")
        write(rq, "e2e/page.spec.ts", 'x("zzz item");\n')
        git(rq, "add", "-A")
        git(rq, "commit", "-q", "-m", "pair")
        git(rq, "branch", "-f", "main", "HEAD")
        write(rq, "src/Page.tsx", pair + "const out = 1;\n")
        git(rq, "commit", "-q", "-am", "drop the template")
        cases.append(("a nested template whose product passes the cap reads as unknown", run(rq)[0] == 1))

        # another source's template widened past the cap or the depth holds nothing; one that renders the literal does
        holder_cfg = dict(CFG)
        pairs = "".join('function P%d({ a = "q%d", b = "r%d" }) {}\n' % (i, i, i) for i in range(20))
        holders = (("past the cap", pairs + "const t = `${a}${b} key`;\n", 1),
                   ("past the depth", 'function P({ a = "q" }) {}\nconst t = `${' + "+".join(["a"] * 10) + '} key`;\n', 1),
                   ("with a hole the file never binds", 'const t = `${a} key`;\n', 1),
                   ("with a string chain the scan cannot read", 'function P({ a = "Add" }) {}\nconst t = `${a.replace("x", "y")} key`;\n', 1),
                   ("with one side of a fallback unbound", 'function P({ a = "Add" }) {}\nconst t = `${a || other} key`;\n', 1),
                   ("with one branch of a ternary unbound", 'function P({ a = "Add" }) {}\nconst t = `${c ? a : other} key`;\n', 1),
                   ("not widened, rendering the literal", 'function P({ a = "Add" }) {}\nconst t = `${a} key`;\n', 0))
        for i, (what, body, want) in enumerate(holders):
            rh = mkrepo(tmp, "h%d" % i, holder_cfg, 'const l = "Add key";\n', "page.getByText('Add key', { exact: true });\n")
            write(rh, "src/Other.tsx", body)
            git(rh, "add", "-A")
            git(rh, "commit", "-q", "-m", "holder")
            git(rh, "branch", "-f", "main", "HEAD")
            write(rh, "src/Page.tsx", "const l = 1;\n")
            git(rh, "commit", "-q", "-am", "drop the literal")
            code_h, out_h = run(rh)
            cases.append(("a template %s %s a removed literal" % (what, "leaves a hit on" if want else "holds"),
                          code_h == want and (want == 0 or places(out_h, "Add key") == [("e2e/page.spec.ts", 1)])
                          and ("held:" in out_h) == (want == 0)))

        # a wide pattern that might render the literal keeps another source from being its one holder
        rw = mkrepo(tmp, "hw", CFG, 'const l = "Add key";\n', "page.getByText('Add key', { exact: true });\n")
        write(rw, "src/Other.tsx", 'const l = "Add key";\n')
        write(rw, "src/Third.tsx", 'const t = `${a} key`;\n')
        git(rw, "add", "-A")
        git(rw, "commit", "-q", "-m", "holders")
        git(rw, "branch", "-f", "main", "HEAD")
        write(rw, "src/Page.tsx", "const l = 1;\n")
        git(rw, "commit", "-q", "-am", "drop the literal")
        code_w, out_w = run(rw)
        cases.append(("a certain holder beside a wide one that might render the literal is not the one holder",
                      code_w == 1 and "held:" not in out_w and "2 other source file(s)" in out_w))

        # a removed pattern with a hole the file never binds fits more than the scan can list: no other source holds it in exact mode
        rp = mkrepo(tmp, "hp", CFG, 'const t = `${a} key`;\n', "page.getByText('Add key', { exact: true });\n")
        write(rp, "src/Other.tsx", 'const l = "Add key";\n')
        git(rp, "add", "-A")
        git(rp, "commit", "-q", "-m", "holder")
        git(rp, "branch", "-f", "main", "HEAD")
        write(rp, "src/Page.tsx", "const l = 1;\n")
        git(rp, "commit", "-q", "-am", "drop the template")
        code_p, out_p = run(rp)
        cases.append(("a removed template with an unbound hole is not held by another source's string",
                      code_p == 1 and "held:" not in out_p))

        # a template another source file still renders in the same shape (its fixed words and its holes) is held, however many render it
        # and however the holes are named: the phrase is still on screen, and a spec's concrete text fits it. The exit code is real drift's.
        # One repo holds every case, each on its own words so no case holds another.
        base_shape = ("const a = `Go to ${label}`;\nconst b = `Jump to ${label}`;\nconst c = `Open ${label}`;\nconst d = `Visit ${label}`;\n"
                      'const w = "Add key";\n')
        rs = mkrepo(tmp, "shape", CFG, base_shape,
                    'x("Go to Settings"); x("Jump to Settings"); x("Open Settings"); x("Visit Settings"); x("Add key");\n')
        write(rs, "src/A.tsx", "const a = `Go to ${place.title}`;\nconst b = `Jump to ${a} now`;\nconst c = 'Open Settings';\nconst d = `Visit ${x}`;\n")
        write(rs, "src/B.tsx", "const a = `Go to ${x}`;\nconst b = `Jump home ${a}`;\nconst c = 'Open Home';\n")
        git(rs, "add", "-A")
        git(rs, "commit", "-q", "-m", "holders")
        git(rs, "branch", "-f", "main", "HEAD")
        write(rs, "src/Page.tsx", "const l = 1;\n")
        git(rs, "commit", "-q", "-am", "drop the templates and the word")
        code_s, out_s = run(rs)
        cases.append(("a template two other sources render in the same shape is held, not a hit",
                      'held: "Go to ${label}" left src/Page.tsx' in out_s and 'drift: "Go to' not in out_s))
        cases.append(("a template one other source renders in the same shape is held too",
                      'held: "Visit ${label}" left src/Page.tsx' in out_s and 'drift: "Visit' not in out_s))
        cases.append(("a template whose fixed words another source's template does not share stays a hit",
                      'drift: "Jump to ${label}" left src/Page.tsx' in out_s and 'held: "Jump' not in out_s))
        cases.append(("a template other sources render only as plain text stays a hit",
                      'drift: "Open ${label}" left src/Page.tsx' in out_s and 'held: "Open' not in out_s))
        cases.append(("held templates leave the exit code to the real drift beside them",
                      code_s == 1 and 'drift: "Add key"' in out_s and "2 moved to another source file" in out_s))

        # a consumer comment quoting a removed literal is not a use
        r36 = mkrepo(tmp, "m13", CFG, 'const a = "Add key";\n', "")
        write(r36, "src/Page.tsx", "const a = 1;\n")
        write(r36, "e2e/page.spec.ts",
              '// the old "Add key" button is gone\n'
              'await page.getByRole("button", { name: "Add key" }).click();\n')
        git(r36, "commit", "-q", "-am", "drop and comment")
        code36, out36 = run(r36)
        cases.append(("a consumer comment quoting a removed literal is not a hit",
                      code36 == 1 and lines_hit(out36, "Add key") == [2]))

        r19 = mkrepo(tmp, "a2", CFG, 'export const ROW = { labels: "Label" };\n', "row.getByLabel('Label', { exact: true });\n")
        write(r19, "src/Field.tsx", '<input aria-label="Label" />\n')
        write(r19, "src/Wide.tsx", "<input aria-label='Label' />\n")
        git(r19, "add", "-A")
        git(r19, "commit", "-q", "-m", "two aria-labels")
        git(r19, "branch", "-f", "main", "HEAD")
        write(r19, "src/Page.tsx", 'export const ROW = { labels: "Tags" };\n')
        git(r19, "commit", "-q", "-am", "plural")
        cases.append(("two sources with the aria-label leave getByLabel a hit", lines_hit(run(r19)[1], "Label") == [1]))

        repo2 = mkrepo(tmp, "b", None, SRC, SPEC)
        write(repo2, "src/Page.tsx", "nothing\n")
        git(repo2, "commit", "-q", "-am", "x")
        code5, out5 = run(repo2)
        cases.append(("no config exits 0 with the not-configured line", code5 == 0 and "drift_scan: not configured" in out5))

        code6, out6 = run(repo, "--bogus")
        cases.append(("a bad argument refuses with accepts and example",
                      code6 == 2 and "accepts:" in out6 and "example:" in out6))
    finally:
        _rm(tmp)
    failed = [n for n, ok in cases if not ok]
    for n, ok in cases:
        print(("PASS " if ok else "FAIL ") + n)
    print("%d/%d passed" % (len(cases) - len(failed), len(cases)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
