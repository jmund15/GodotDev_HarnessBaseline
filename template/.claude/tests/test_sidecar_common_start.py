#!/usr/bin/env python3
"""Proof of the two launcher start-cost cuts in `scripts/lib/sidecar_common.sh`: `sc_to_native` converts a path in
bash with the answer `cygpath -w` gives, and `sc_ensure_launch_id` builds a canonical, unique launch id without a
Python start. A launch calls the first about thirty times and the second once; each cost an exec.

Run: python3 .claude/tests/test_sidecar_common_start.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / ".claude/tools"))
import sidecar_launch  # noqa: E402

BASH = sidecar_launch.git_bash()
LIB = ".claude/scripts/lib/sidecar_common.sh"

# Shapes a launch converts, then the ones that must still reach cygpath for its normalizing. `cygpath -w` is the oracle
# and it reads the real /tmp, so a nested probe folder takes a name no file there can hold (a stray `/tmp/a` file
# makes cygpath refuse `/tmp/a/x` while the textual conversion still answers).
PROBE = "scprobe" + uuid.uuid4().hex[:8]
PATHS = ["/tmp/tmp.abc", "/tmp/", "/tmp/%s/b.c.ratelimit" % PROBE, "C:/Users/dev/x y/z", "c:/x/y", "/c/Users/dev/a", "/C/x",
         "/c/", "C:/", "C:/trail/", "'C:\\already\\native'", "C:/a/../b", "/tmp/a/./b", "/tmp/..", "//server/share/x",
         "/usr/bin/x", "relative/p", "/d/x.y", "C:\\mix/ed"]


def run(script, *args, env=None):
    return subprocess.run([BASH, "-c", script, "_", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=120, env=env)


# Shapes a launch hands the path helpers, then the odd ones the tools answer for themselves: drive letters, backslashes,
# trailing and doubled slashes, a bare name, the root. msys `dirname` keeps `//` and reads `C:/` as `C:`.
ODD = ["C:/Users/x/brief.md", "C:\\Users\\x\\brief.md", "C:/brief.md", "/brief.md", "brief.md", "./brief.md", "a//b//", "/a/b/", "",
       "/", "//", "C:/", "C:", "a/b", "/c/Users/x/", "a\\b/c", "//a//b", "a/", "x y/z w", "-x/y", "/tmp/a b/c.md", "a/b/c/"]
# The shapes a launch passes, which must never start dirname or basename.
COMMON = ["C:/Users/x/brief.md", "/c/Users/x/brief.md", "/tmp/x/job.record.json", "a/b", "brief.md", "./brief.md", "/brief.md", "/a/b/"]


class StartCost(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'cygpath translates Git Bash paths for Windows Python')
    def test_sc_to_native_answers_as_cygpath_does(self):
        probe = "; ".join('printf "%%s\\t%%s\\n" "$(sc_to_native %s)" "$(cygpath -w %s)"' % (p if p.startswith("'") else "'%s'" % p,
                                                                                         p if p.startswith("'") else "'%s'" % p)
                          for p in PATHS)
        done = run(". %s; %s" % (LIB, probe))
        self.assertEqual(done.returncode, 0, done.stderr)
        rows = [line.split("\t") for line in done.stdout.splitlines()]
        self.assertEqual(len(rows), len(PATHS), done.stdout)
        for path, (got, want) in zip(PATHS, rows):
            self.assertEqual(got, want, path)

    def test_sc_to_native_spawns_no_cygpath_for_the_common_shapes(self):
        # `cygpath` shadowed by a function that fails the call: a common shape must not reach it.
        done = run(". %s; cygpath() { echo SPAWNED; }; SC_TMP_NATIVE='C:\\T'; "
                   "for p in /tmp/x /c/Users/a C:/Users/a 'C:\\a\\b'; do sc_to_native \"$p\"; echo; done" % LIB)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("SPAWNED", done.stdout)
        self.assertIn("C:\\T\\x", done.stdout)

    def test_sc_to_native_empty_and_odd_shapes_still_go_through_cygpath(self):
        done = run(". %s; cygpath() { echo VIA_CYGPATH; }; sc_to_native 'C:/a/../b'; sc_to_native 'rel/p'; sc_to_native ''" % LIB)
        self.assertEqual(done.stdout.split(), ["VIA_CYGPATH", "VIA_CYGPATH"], done.stdout)

    def test_launch_id_is_a_canonical_unique_version_4_uuid_made_in_bash(self):
        done = run(". %s; python3() { echo PYTHON_STARTED >&2; return 1; }; "
                   "for i in $(seq 1 40); do SC_LAUNCH_ID=''; sc_ensure_launch_id || exit 3; echo \"$SC_LAUNCH_ID\"; done" % LIB)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("PYTHON_STARTED", done.stderr)
        ids = done.stdout.split()
        self.assertEqual(len(ids), 40)
        self.assertEqual(len(set(ids)), 40, "launch ids must never repeat")
        for value in ids:
            parsed = uuid.UUID(value)
            self.assertEqual(str(parsed), value)
            self.assertEqual(parsed.version, 4)

    def test_an_id_already_set_is_kept(self):
        done = run(". %s; SC_LAUNCH_ID=fixed-id; sc_ensure_launch_id; echo \"$SC_LAUNCH_ID $SIDECAR_LAUNCH_ID\"" % LIB)
        self.assertEqual(done.stdout.split(), ["fixed-id", "fixed-id"])


    def test_dirname_and_basename_helpers_answer_as_the_tools_do(self):
        script = (". %s; bad=0; for p in \"$@\"; do sc_dirname d \"$p\"; sc_basename b \"$p\"; "
                  "wd=\"$(dirname -- \"$p\")\"; wb=\"$(basename -- \"$p\")\"; "
                  "[ \"$d\" = \"$wd\" ] && [ \"$b\" = \"$wb\" ] || { bad=1; printf 'MISMATCH [%%s] got [%%s][%%s] want [%%s][%%s]\\n' "
                  "\"$p\" \"$d\" \"$b\" \"$wd\" \"$wb\"; }; done; exit $bad" % LIB)
        done = run(script, *ODD)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_dirname_and_basename_helpers_start_no_tool_for_the_common_shapes(self):
        script = (". %s; dirname() { echo SPAWNED; }; basename() { echo SPAWNED; }; "
                  "for p in \"$@\"; do sc_dirname d \"$p\"; sc_basename b \"$p\"; done; echo done" % LIB)
        done = run(script, *COMMON)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("SPAWNED", done.stdout)

    def test_abs_file_joins_the_resolved_directory_to_the_name_and_leaves_the_shell_where_it_was(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = tmp.replace("\\", "/")
            script = (". %s; mkdir -p \"$1/in dir\"; : > \"$1/in dir/f.md\"; cd \"$1\"; OLDPWD=/keep; "
                      "bad=0; for p in \"in dir/f.md\" \"$1/in dir/f.md\" \"nodir/f.md\" \"f.md\" \"in dir/../f.md\"; do "
                      "sc_abs_file a \"$p\"; w=\"$(cd \"$(dirname \"$p\")\" 2>/dev/null && pwd)/$(basename \"$p\")\"; "
                      "[ \"$a\" = \"$w\" ] || { bad=1; echo \"MISMATCH [$p] got [$a] want [$w]\"; }; done; "
                      "[ \"$OLDPWD\" = /keep ] && [ \"${#DIRSTACK[@]}\" = 1 ] || { bad=1; echo SHELL_STATE_MOVED; }; "
                      "[ \"$PWD\" = \"$(pwd)\" ] || bad=1; exit $bad" % LIB)
            done = run(script, tmp)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_slurp_and_cat_read_a_file_as_cat_does(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = tmp.replace("\\", "/")
            script = (". %s; cd \"$1\"; printf 'one\\ntwo\\n\\n\\n' > a; printf 'no newline' > b; printf 'x\\r\\ny\\r\\n\\r\\n' > c; : > d; printf 'p\\0q\\n' > e; bad=0; "
                      "for f in a b c d e; do sc_slurp v \"$f\"; [ \"$v\" = \"$(cat \"$f\")\" ] || { bad=1; echo \"SLURP $f\"; }; "
                      "[ \"$(sc_cat \"$f\"; echo x)\" = \"$(cat \"$f\"; echo x)\" ] || { bad=1; echo \"CAT $f\"; }; done; "
                      "sc_slurp --no-cr v c; [ \"$v\" = \"$(tr -d '\\r' < c)\" ] || { bad=1; echo NOCR; }; "
                      "sc_slurp v missing && { bad=1; echo MISSING_OK; }; [ -z \"$v\" ] || { bad=1; echo MISSING_VALUE; }; exit $bad" % LIB)
            done = run(script, tmp)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_mktemp_helper_makes_distinct_empty_files_under_tmpdir_and_keeps_noclobber_as_it_was(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = tmp.replace("\\", "/")
            env = dict(os.environ, TMPDIR=tmp)
            script = (". %s; mktemp() { echo SPAWNED; }; for i in $(seq 1 30); do sc_mktemp f || exit 3; [ -f \"$f\" ] && [ ! -s \"$f\" ] || exit 4; "
                      "case \"$f\" in \"$TMPDIR\"/*) ;; *) exit 5 ;; esac; echo \"$f\"; done; "
                      "case $- in *C*) exit 6 ;; esac; set -C; sc_mktemp f; case $- in *C*) ;; *) exit 7 ;; esac" % LIB)
            done = run(script, env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        names = done.stdout.split()
        self.assertEqual(len(set(names)), 30)
        self.assertNotIn("SPAWNED", done.stdout)

    def test_utc_now_matches_date_u(self):
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        done = run(". " + LIB + "; a=\"$(date -u +" + fmt + ")\"; sc_utc_now v; b=\"$(date -u +" + fmt + ")\"; echo \"$a $v $b\"")
        before, got, after = done.stdout.split()
        self.assertRegex(got, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertTrue(before <= got <= after, done.stdout)

    @unittest.skipUnless(os.name == 'nt', 'cygpath translates Git Bash paths for Windows Python')
    def test_native_posix_and_mixed_path_helpers_answer_as_cygpath_does(self):
        paths = [p for p in PATHS if not p.startswith("'")] + ["C:/Users/dev/AppData/Local/Temp/x.cmd", "c:/Users/a b/c.cmd", "C:\\a\\b", "C:/x/../y"]
        script = (". %s; bad=0; for p in \"$@\"; do sc_native n \"$p\"; w=\"$(cygpath -w \"$p\")\"; [ \"$n\" = \"$w\" ] || { bad=1; echo \"NATIVE [$p] [$n] [$w]\"; }; "
                  "sc_native_m m \"$p\"; w=\"$(cygpath -m \"$p\")\"; [ \"$m\" = \"$w\" ] || { bad=1; echo \"MIXED [$p] [$m] [$w]\"; }; "
                  "sc_posix u \"$p\"; w=\"$(cygpath -u \"$p\")\"; [ \"$u\" = \"$w\" ] || { bad=1; echo \"POSIX [$p] [$u] [$w]\"; }; done; exit $bad" % LIB)
        done = run(script, *paths)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    @unittest.skipUnless(os.name == 'nt', 'cygpath translates Git Bash paths for Windows Python')
    def test_native_helpers_start_no_cygpath_for_the_common_shapes(self):
        done = run(". %s; cygpath() { echo SPAWNED; }; for p in /tmp/x /c/Users/a C:/Users/a; do sc_native v \"$p\"; sc_native_m v \"$p\"; done; "
                   "sc_posix v C:/Users/a; echo done" % LIB)
        self.assertNotIn("SPAWNED", done.stdout)

    def test_dir_w_answers_as_the_subshell_cd_and_pwd_w_did(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = tmp.replace("\\", "/")
            script = (". %s; mkdir -p \"$1/d\"; : > \"$1/d/f\"; bad=0; for p in \"$1/d/f\" \"$1/d/\" \"$1/nodir/f\"; do "
                      "w=\"$(cd \"$(dirname \"$p\")\" 2>/dev/null && { pwd -W 2>/dev/null || pwd; })\"; wrc=$?; sc_dir_w g \"$p\"; grc=$?; "
                      "[ \"$grc\" = \"$wrc\" ] || { bad=1; echo \"RC [$p] $grc $wrc\"; }; "
                      "[ \"$grc\" != 0 ] || [ \"$g\" = \"$w\" ] || { bad=1; echo \"DIRW [$p] [$g] [$w]\"; }; done; exit $bad" % LIB)
            done = run(script, tmp)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


    def test_cmd_env_value_answers_as_the_grep_head_sed_tr_pipeline_did(self):
        files = {
            "plain": b"set K=abc\r\nset OTHER=x\r\n",
            "lf": b"set K=abc\n",
            "quoted": b'set K="a b c"\r\n',
            "one_quote": b'set K="abc\r\n',
            "two_quotes_inside": b'set K="a"b"\r\n',
            "empty_quotes": b'set K=""\r\n',
            "empty": b"set K=\r\n",
            "spaces": b"  \t set   K=abc\r\n",
            "upper_set": b"SET K=abc\r\n",
            "mixed_name": b"Set k=abc\r\n",
            "first_of_two": b"set K=first\r\nset K=second\r\n",
            "later_line": b"rem note\r\nset OTHER=1\r\nset K=later\r\n",
            "value_with_equals": b"set K=a=b=c\r\n",
            "no_final_newline": b"set K=tail",
            "longer_name": b"set K_OLD=zzz\r\nset K=right\r\n",
            "name_in_comment": b"rem set K=nope\r\n",
            "no_match": b"set OTHER=1\r\n",
            "blank": b"",
            "inner_cr": b"set K=a\rb\r\n",
            "regex_chars": b"set K=a.*[x]$\r\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp = tmp.replace("\\", "/")
            for name, data in files.items():
                Path(tmp, name).write_bytes(data)
            script = (". %s; cd \"$1\"; bad=0; for f in %s missing; do "
                      "sc_cmd_env_value v \"$f\" K; "
                      "w=\"$(grep -iE '^[[:space:]]*set[[:space:]]+K=' \"$f\" 2>/dev/null | head -1 | sed -E 's/^[[:space:]]*set[[:space:]]+K=//' "
                      "| tr -d '\\r' | sed -E 's/^\"(.*)\"$/\\1/')\"; "
                      "[ \"$v\" = \"$w\" ] || { bad=1; echo \"VALUE [$f] got [$v] want [$w]\"; }; done; exit $bad" % (LIB, " ".join(files)))
            done = run(script, tmp)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_cmd_env_value_starts_no_tool_and_keeps_the_shell_options_it_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = tmp.replace("\\", "/")
            Path(tmp, "f").write_bytes(b"set K=abc\r\n")
            Path(tmp, "g").write_bytes(b"SET K=abc\r\n")
            script = (". %s; grep() { echo SPAWNED; }; head() { echo SPAWNED; }; sed() { echo SPAWNED; }; tr() { echo SPAWNED; }; "
                      "shopt -u nocasematch; sc_cmd_env_value v \"$1/f\" K; shopt -q nocasematch && exit 3; "
                      "shopt -s nocasematch; sc_cmd_env_value v \"$1/f\" K; shopt -q nocasematch || exit 4; echo \"$v\"; "
                      "sc_cmd_env_value u \"$1/g\" K; shopt -u nocasematch; sc_cmd_env_value w \"$1/g\" K; "
                      "[ \"$u\" = \"$w\" ] || exit 5" % LIB)
            done = run(script, tmp)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("SPAWNED", done.stdout)
        self.assertEqual(done.stdout.split(), ["abc"])


class SourceFacts(unittest.TestCase):
    """`sc_source_facts` reads a fact tool's block in bash: no mktemp, grep, head or tr runs, and the verdicts stay."""

    def facts(self, tool_body, *flags):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = tmp.replace("\\", "/")
            env = dict(os.environ, TMPDIR=tmp)
            script = (". %s; mktemp() { echo SPAWNED; }; grep() { echo SPAWNED; }; head() { echo SPAWNED; }; tr() { echo SPAWNED; }; "
                      "tool() { %s; }; A=unset; B=unset; sc_source_facts %s tool; rc=$?; echo \"rc=$rc A=$A B=$B\"; "
                      "printf 'error=[%%s]\\n' \"$SC_FACTS_ERROR\"; ls -A \"$TMPDIR\" | wc -l" % (LIB, tool_body, " ".join(flags)))
            return run(script, env=env).stdout

    def test_a_good_block_sets_its_names_and_leaves_no_file(self):
        out = self.facts("printf 'A=1\\nB=%stwo words%s\\n' \"'\" \"'\"")
        self.assertIn("rc=0 A=1 B=two words", out)
        self.assertNotIn("SPAWNED", out)
        self.assertEqual(out.split()[-1], "0")

    def test_a_line_that_does_not_begin_with_a_name_is_refused_with_its_number_and_text(self):
        out = self.facts("printf 'A=1\\nnot an assignment: x\\nB=2\\n'")
        self.assertIn("rc=4 A=unset B=unset", out)
        self.assertIn("error=[the fact tool printed a line that does not begin NAME= (line 2): not an assignment: x]", out)
        self.assertEqual(out.split()[-1], "0")

    def test_a_blank_line_is_a_refused_line(self):
        out = self.facts("printf 'A=1\\n\\nB=2\\n'")
        self.assertIn("rc=4", out)
        self.assertIn("(line 2): ]", out)

    def test_a_required_name_the_block_lacks_is_a_producer_mismatch(self):
        out = self.facts("printf 'A=1\\n'", "--require", "A", "--require", "B")
        self.assertIn("rc=4 A=unset B=unset", out)
        self.assertIn("error=[the fact tool printed no B= assignment]", out)

    def test_a_required_name_the_block_has_is_accepted(self):
        out = self.facts("printf 'A=1\\nB=2\\n'", "--require", "A", "--require", "B")
        self.assertIn("rc=0 A=1 B=2", out)

    def test_a_failing_tool_passes_its_exit_code_and_its_stderr_without_carriage_returns(self):
        out = self.facts("printf 'boom\\r\\nlast\\r\\n\\n' >&2; return 7")
        self.assertIn("rc=7 A=unset B=unset", out)
        self.assertIn("error=[boom\nlast]", out)
        self.assertEqual(out.split()[-1], "0")


if __name__ == "__main__":
    unittest.main()
