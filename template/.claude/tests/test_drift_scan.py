"""Proof for tools/drift_scan.py: a removed string literal that a consumer file still holds is reported.

Fixtures are planted git repos under the system temp directory, each with its own planted adaptation file.

    python3 .claude/tests/test_drift_scan.py
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.abspath(os.path.join(HERE, "..", "tools", "drift_scan.py"))
ADAPT = ".claude/skills/project_subsystems/adaptation.json"
FIXTURES = os.path.join(HERE, "fixtures", "drift_scan")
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


def mkrepo(tmp, name, cfg, src, spec):
    repo = os.path.join(tmp, name)
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    if cfg is not None:
        write(repo, ADAPT, json.dumps({"drift_scan": cfg}))
    write(repo, "src/Page.tsx", src)
    write(repo, "e2e/page.spec.ts", spec)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "work")
    return repo


def run(repo, *args):
    r = subprocess.run([sys.executable, TOOL, "--repo", repo, *args], capture_output=True, text=True, encoding="utf-8")
    return r.returncode, r.stdout + r.stderr


SRC = '<button aria-label="Add key">Add key</button>\nconst x = "ab";\nconst y = "data-old";\nconst k = \'Keep label\';\n'
SPEC = "await page.getByRole('button', { name: 'Add key' }).click();\nawait x('ab'); x('data-old'); x('Keep label');\n"


def main():
    tmp = tempfile.mkdtemp(prefix="drift_scan_")
    cases = []
    try:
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

        repo3 = mkrepo(tmp, "c", CFG, "const a = 'Task';\n", "")
        write(repo3, "e2e/page.spec.ts",
              "x('Tasks'); x('Task list'); y(`Task force`);\n"
              "x(\"Task\");\n"
              "x(`Task`);\n"
              "x(/Task/i);\n"
              "x(/^Task$/);\n"
              "x('Task ');\n")
        git(repo3, "add", "-A")
        git(repo3, "commit", "-q", "-m", "spec")
        write(repo3, "src/Page.tsx", "const a = 'Job';\n")
        git(repo3, "commit", "-q", "-am", "rename")
        code7, out7 = run(repo3)
        cases.append(("a longer quoted string holding the literal is not a hit", "e2e/page.spec.ts:1\n" not in out7))
        cases.append(("a double-quoted, backtick and regex literal that is the whole text each hit",
                      all("e2e/page.spec.ts:%d\n" % n in out7 for n in (2, 3, 4, 5, 6))))
        cases.append(("the summary counts only the whole-string lines", "5 consumer line(s)" in out7))

        # r31 case 1: the literal left a tape but a source file the diff did not touch still renders it
        repo4 = mkrepo(tmp, "d", CFG, "x\n", "")
        write(repo4, "src/ui/Tape.tsx", "export const Tape = () => <button aria-label={`Go to ${p}, where it lives`} />;\n")
        write(repo4, "src/features/mentions/PlaceTrail.tsx", 'return <Breadcrumb crumbs={crumbs} label="Where it lives" />;\n')
        write(repo4, "e2e/task-view.spec.ts",
              'await page.getByRole("navigation", { name: "Where it lives" }).last().click();\n'
              'await page.getByRole("navigation", { name: "Where it lives" }).first().click();\n')
        git(repo4, "add", "-A")
        git(repo4, "commit", "-q", "-m", "tape")
        code8, out8 = run(repo4, "--diff-file", os.path.join(FIXTURES, "r31_tape.diff"))
        cases.append(("a literal one untouched source file still holds is not a hit, and the note names that file",
                      code8 == 0 and "drift:" not in out8 and "src/features/mentions/PlaceTrail.tsx" in out8
                      and "2 consumer line(s) not listed" in out8))

        # r31 case 2: the diff moved the literal into another source file, which sits among many that hold it
        repo5 = mkrepo(tmp, "e", CFG, "x\n", "")
        write(repo5, "src/features/types/StepCards.tsx", "<LabelsField value={v} />\n")
        write(repo5, "src/features/tasks/TaskFields.tsx", 'export function LabelsField({ label = "Labels", value }) {}\n')
        for n in ("LabelChips", "LabelPicker", "TaskPaper"):
            write(repo5, "src/features/tasks/%s.tsx" % n, '<Field label="Labels" />\n')
        write(repo5, "e2e/labels.spec.ts", 'const labels = card.getByRole("list", { name: "Labels", exact: true });\n')
        git(repo5, "add", "-A")
        git(repo5, "commit", "-q", "-m", "labels")
        code9, out9 = run(repo5, "--diff-file", os.path.join(FIXTURES, "r31_labels.diff"))
        cases.append(("a literal the diff added to another source file is not a hit, and the note names that file",
                      code9 == 0 and "drift:" not in out9 and "src/features/tasks/TaskFields.tsx" in out9))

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
            return sorted(int(l.rsplit(":", 1)[1]) for l in out.splitlines() if l.startswith('drift: "%s"' % text))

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
