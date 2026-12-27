"""Proofs for scripts/engine_run.ps1: it holds its project's checkout lock plus one runtime slot and passes Godot arguments through."""
import os
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".claude/scripts/engine_run.ps1"
SLOTS = ROOT / ".claude/scripts/RuntimeSlots.ps1"
HOLD = (
    f". '{SLOTS}'; "
    "$ms = @(); $ok = $true; "
    "foreach ($n in @(NAMES)) { $m = [System.Threading.Mutex]::new($false, $n); "
    "if ($m.WaitOne(20000)) { $ms += $m } else { $ok = $false; break } } "
    "if ($ok) { 'HOLDING'; [Console]::Out.Flush(); Start-Sleep -Seconds 30 } else { 'BUSY' }"
)


def checkout_holder(repo):
    return HOLD.replace("NAMES", f"Get-CheckoutLockName -Repo '{repo}'")


def run(*args, timeout=None, env=None):
    return subprocess.run(["pwsh", "-NoProfile", "-File", str(SCRIPT), *args],
                          capture_output=True, text=True, timeout=timeout, env=env)


class Lane:
    """Planted slot and lock names, record dir and LOCALAPPDATA, so a case never waits on the machine's live runs."""

    def __init__(self, tmp):
        tag = uuid.uuid4().hex[:8]
        self.slots = [f"Local\\engine-run-test-{tag}-slot0", f"Local\\engine-run-test-{tag}-slot1"]
        self.names = ["-SlotNames", ",".join(self.slots)]
        self.switches = [*self.names, "-CheckoutLockName", f"Local\\engine-run-test-{tag}-checkout",
                         "-RecordDir", str(Path(tmp) / "records")]
        self.tmp = Path(tmp)
        # No machine engine: a case that starts one plants it.
        self.env = dict(os.environ, LOCALAPPDATA=str(self.tmp / "local"), GODOT_BIN=(self.tmp / "no_engine").as_posix())

    def plant_engine(self, body):
        """The engine this lane starts: a Bash script running `body`."""
        fake = self.tmp / "fake_godot.sh"
        fake.write_bytes(("#!/usr/bin/env bash\n" + body + "\n").encode())
        self.env["GODOT_BIN"] = fake.as_posix()

    def run(self, *args, switches=None):
        return run(*(self.switches if switches is None else switches), *args, env=self.env)

    def slot_holder(self):
        return HOLD.replace("NAMES", ",".join(f"'{name}'" for name in self.slots))


# A fake engine and a fake `dotnet`: both write what they were asked to FAKE_CALLS; the import writes the cache folder.
FAKE = """import os, sys
args = sys.argv[2:]
if "--version" in args:
    print("4.8.0.stable.mono.official")
    sys.exit(0)
with open(os.environ["FAKE_CALLS"], "a") as calls:
    calls.write(sys.argv[1] + " " + " ".join(args) + "\\n")
if "--import" in args:
    if os.environ.get("FAKE_IMPORT_EXIT"):
        sys.exit(int(os.environ["FAKE_IMPORT_EXIT"]))
    os.makedirs(os.path.join(args[args.index("--path") + 1], ".godot", "imported"), exist_ok=True)
"""


def start_holder(command):
    return subprocess.Popen(["pwsh", "-NoProfile", "-Command", command],
                            stdout=subprocess.PIPE, text=True)


@unittest.skipUnless(sys.platform == "win32", "named Windows mutex")
class EngineRunTests(unittest.TestCase):
    def test_probe_reports_free_when_nobody_holds_the_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = Lane(tmp).run("-Probe", "--path", tmp)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual("FREE", result.stdout.strip())

    def test_every_slot_held_blocks_probe_and_times_out_a_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            lane = Lane(tmp)
            holder = start_holder(lane.slot_holder())
            try:
                self.assertEqual("HOLDING", holder.stdout.readline().strip())
                probe = lane.run("-Probe", "--path", tmp)
                self.assertEqual(3, probe.returncode, probe.stdout + probe.stderr)
                self.assertEqual("HELD", probe.stdout.strip())
                blocked = lane.run("-TimeoutSec", "2", "--path", tmp, "--version")
                self.assertEqual(3, blocked.returncode, blocked.stdout + blocked.stderr)
                self.assertIn("LOCK_TIMEOUT", blocked.stdout)
            finally:
                holder.kill()
                holder.wait()

    def test_checkout_lock_holder_blocks_only_its_own_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            mine_dir, other = Path(tmp) / "mine", Path(tmp) / "other"
            mine_dir.mkdir()
            other.mkdir()
            lane = Lane(tmp)
            # The checkout lock keeps its own per-project name here: that naming is what this case proves.
            own = [*lane.names, "-RecordDir", str(Path(tmp) / "records")]
            holder = start_holder(checkout_holder(mine_dir))
            try:
                self.assertEqual("HOLDING", holder.stdout.readline().strip())
                mine = lane.run("-Probe", "--path", str(mine_dir), switches=own)
                self.assertEqual(3, mine.returncode, mine.stdout + mine.stderr)
                self.assertEqual("HELD", mine.stdout.strip())
                theirs = lane.run("-Probe", "--path", str(other), switches=own)
                self.assertEqual(0, theirs.returncode, theirs.stdout + theirs.stderr)
                self.assertEqual("FREE", theirs.stdout.strip())
                blocked = lane.run("-TimeoutSec", "2", "--path", str(mine_dir), "--version", switches=own)
                self.assertEqual(3, blocked.returncode, blocked.stdout + blocked.stderr)
                self.assertIn("LOCK_TIMEOUT", blocked.stdout)
            finally:
                holder.kill()
                holder.wait()

    def test_no_engine_arguments_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = Lane(tmp).run("-TimeoutSec", "5")
            self.assertEqual(2, result.returncode, result.stdout + result.stderr)

    def test_lone_double_dash_passes_through_to_godot(self):
        with tempfile.TemporaryDirectory() as tmp:
            lane = Lane(tmp)
            lane.plant_engine("printf '%s\\n' \"$@\"")
            result = lane.run("-TimeoutSec", "5", "--path", tmp, "--", "--seed=1")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("--\n--seed=1\n", result.stdout.replace("\r", ""))
            self.assertEqual("FREE", lane.run("-Probe").stdout.strip(), "the locks are released after the run")

    def test_engine_process_is_registered_as_the_slot_runner_and_its_exit_code_returned(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("$bashExe = Get-GitBash", text)
        self.assertRegex(text, r"Start-Process -FilePath \$bashExe .*-NoNewWindow -PassThru")
        self.assertIn("Set-RuntimeSlotRunner -Lease $lease -Process $p", text)
        self.assertIn("exit $code", text)

    def test_arguments_with_spaces_reach_the_engine_as_one_argument(self):
        with tempfile.TemporaryDirectory(prefix="engine run ") as spaced:
            lane = Lane(spaced)
            lane.plant_engine("printf '<%s>' \"$@\"")
            result = lane.run("-TimeoutSec", "5", "--path", spaced, "a b.tscn")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertIn("<a b.tscn>", result.stdout)

    def test_colon_bearing_user_arguments_pass_through_intact(self):
        argv = ["--path", str(ROOT), "res://Playtest/Probes/x.tscn", "--",
                "--strip-out=res://art_pipeline/.review/a/", "--seed=1", "-x:y", "C:/abs/path"]
        result = run("-DryRun", *argv)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(argv, result.stdout.splitlines())

    def test_dry_run_with_a_project_path_prints_the_argv_unchanged(self):
        argv = ["--path", str(ROOT), "res://x.tscn"]
        result = run("-DryRun", *argv)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(argv, result.stdout.splitlines())

    def test_relative_log_file_resolves_against_the_callers_directory(self):
        # Godot resolves a relative --log-file against the --path project and segfaults when that
        # directory is missing there (4.7.1 core/io/logger.cpp RotatedFileLogger::rotate_file).
        with tempfile.TemporaryDirectory() as caller:
            proj = str(Path(caller) / "proj")
            result = subprocess.run(
                ["pwsh", "-NoProfile", "-File", str(SCRIPT), "-DryRun", "--path", proj, "--log-file", "logs/run.log",
                 "res://x.tscn", "--", "--log-file", "user/arg.log"],
                capture_output=True, text=True, cwd=caller)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(["--path", proj, "--log-file", str(Path(caller) / "logs" / "run.log"), "res://x.tscn",
                              "--", "--log-file", "user/arg.log"], result.stdout.splitlines())

    def test_the_engine_always_names_its_project_in_full(self):
        # GodotProcess.ps1 reads whose game a process is from its command line, and one it cannot place counts as
        # live on every checkout: a game started with `--path .` stopped the test runs of every other lane.
        with tempfile.TemporaryDirectory() as caller:
            (Path(caller) / "sub").mkdir()
            (Path(caller) / "project.godot").write_text("", encoding="utf-8")
            for given, named in ((["--path", "."], caller), (["--path", "sub"], str(Path(caller) / "sub")), ([], caller)):
                result = subprocess.run(
                    ["pwsh", "-NoProfile", "-File", str(SCRIPT), "-DryRun", *given, "res://x.tscn", "--", "--path", "."],
                    capture_output=True, text=True, cwd=caller)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(["--path", named, "res://x.tscn", "--", "--path", "."],
                                 [line.rstrip("\\/") for line in result.stdout.splitlines()], given)

    def test_absolute_and_engine_scheme_log_files_pass_through(self):
        for log in ("C:/abs/run.log", "user://logs/run.log", "res://run.log"):
            argv = ["--path", str(ROOT), "--log-file", log, "res://x.tscn"]
            result = run("-DryRun", *argv)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(argv, result.stdout.splitlines(), log)

    def _run_fake_engine(self, body):
        with tempfile.TemporaryDirectory() as tmp:
            lane = Lane(tmp)
            lane.plant_engine(body)
            return lane.run("-TimeoutSec", "5", "--path", tmp, "x.tscn")

    def test_an_engine_killed_by_a_signal_exits_128_plus_the_signal(self):
        # Git Bash reports a signal death to Windows as signal << 8 (SIGSEGV = 2816), which a POSIX caller's
        # 8-bit status truncates to 0: a crashed boot read as a clean exit.
        result = self._run_fake_engine("kill -SEGV $$")
        self.assertEqual(139, result.returncode, result.stdout + result.stderr)

    def test_an_engine_exit_code_below_256_passes_through(self):
        result = self._run_fake_engine("exit 3")
        self.assertEqual(3, result.returncode, result.stdout + result.stderr)

    def planted(self, tmp):
        """A git checkout with a Godot project that was never imported, and the fake engine and `dotnet`."""
        base = Path(tmp).resolve()
        repo = base / "repo"
        repo.mkdir()
        (repo / "project.godot").write_text("", encoding="utf-8")
        (repo / ".gitignore").write_text(".godot/\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        (base / "fake.py").write_text(FAKE, encoding="utf-8")
        for name in ("godot", "dotnet"):
            (base / (name + ".cmd")).write_bytes(
                ('@"%s" "%%~dp0fake.py" %s %%*\r\n' % (sys.executable, name)).encode())
        env = dict(os.environ, GODOT_BIN=(base / "godot.cmd").as_posix(), FAKE_CALLS=str(base / "calls.log"),
                   LOCALAPPDATA=str(base / "local"), HARNESS_LIVE_EDITOR_CHECKOUTS="")
        return base, repo, env

    def launch(self, base, env, *args, cwd=None):
        tag = uuid.uuid4().hex[:8]
        return subprocess.run(["pwsh", "-NoProfile", "-File", str(SCRIPT), "-TimeoutSec", "60",
                               "-SlotNames", f"Local\\engine-run-test-{tag}-slot0",
                               "-CheckoutLockName", f"Local\\engine-run-test-{tag}-checkout",
                               "-RecordDir", str(base / "records"), *args],
                              capture_output=True, text=True, env=env, cwd=cwd or base)

    def calls(self, base):
        log = base / "calls.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_a_stale_project_is_imported_before_the_engine_is_launched_and_checked_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, repo, env = self.planted(tmp)
            result = self.launch(base, env, "--headless", "--path", str(repo), "x.tscn")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            calls = self.calls(base)
            self.assertEqual(2, len(calls), calls)
            self.assertIn("--import", calls[0])
            self.assertNotIn("--import", calls[1])
            self.assertNotIn("--harness-imported", calls[1])
            self.assertIn("IMPORT=RAN", result.stderr)
            self.assertEqual(1, (result.stdout + result.stderr).count("IMPORT="), "the launcher checked it again")

    def test_a_launch_after_a_code_edit_builds_first_and_a_test_run_does_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, repo, env = self.planted(tmp)
            env["PATH"] = str(base) + os.pathsep + env["PATH"]
            (repo / "Game.csproj").write_text("<Project/>", encoding="utf-8")
            # The file and its .uid exist from the start: a new C# file is imported, an edited one is not.
            (repo / "A.cs").write_text("class A {}", encoding="utf-8")
            (repo / "A.cs.uid").write_text("uid://a", encoding="utf-8")
            assembly = repo / ".godot/mono/temp/bin/Debug/Game.dll"
            assembly.parent.mkdir(parents=True)
            assembly.write_text("x", encoding="utf-8")
            first = self.launch(base, env, "--path", str(repo), "x.tscn")
            self.assertEqual(0, first.returncode, first.stdout + first.stderr)
            (repo / "A.cs").write_text("class A { int b; }", encoding="utf-8")
            (base / "calls.log").unlink()
            self.launch(base, env, "-Exec", "-Repo", str(repo), str(base / "dotnet.cmd"), "test")
            self.assertEqual(["dotnet test"], [" ".join(call.split()[:2]) for call in self.calls(base)])
            (base / "calls.log").unlink()
            result = self.launch(base, env, "--path", str(repo), "x.tscn")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            calls = self.calls(base)
            self.assertEqual(["dotnet build", "godot --path"], [" ".join(call.split()[:2]) for call in calls])
            self.assertNotIn("--import", calls[1], "the edit declares no class, so nothing is imported")

    def test_without_a_path_the_callers_project_is_the_one_imported(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, repo, env = self.planted(tmp)
            result = self.launch(base, env, "--headless", "x.tscn", cwd=repo)
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            calls = self.calls(base)
            self.assertEqual(2, len(calls), calls)
            self.assertIn("--path %s --import" % repo, calls[0])

    def test_a_failed_import_launches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, repo, env = self.planted(tmp)
            env["FAKE_IMPORT_EXIT"] = "9"
            for args in (["--headless", "--path", str(repo), "x.tscn"],
                         ["-Exec", "-Repo", str(repo), str(base / "dotnet.cmd"), "test"]):
                result = self.launch(base, env, *args)
                self.assertEqual(4, result.returncode, result.stdout + result.stderr)
                self.assertIn("IMPORT=FAILED", result.stderr)
            self.assertTrue(all("--import" in call for call in self.calls(base)), self.calls(base))

    def test_exec_dotnet_test_imports_its_repo_before_the_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, repo, env = self.planted(tmp)
            result = self.launch(base, env, "-Exec", "-Repo", str(repo), str(base / "dotnet.cmd"), "test")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            calls = self.calls(base)
            self.assertEqual(["godot", "dotnet"], [call.split()[0] for call in calls], calls)

    def test_a_launch_that_imports_for_itself_is_not_imported_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            base, repo, env = self.planted(tmp)
            result = self.launch(base, env, "--headless", "--path", str(repo), "--import", "--quit")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)
            self.assertEqual(1, len(self.calls(base)), self.calls(base))

    def _run_exec(self, code):
        with tempfile.TemporaryDirectory() as tmp:
            return Lane(tmp).run("-Exec", "-Repo", tmp, "-Label", "exit-map",
                                 sys.executable, "-c", f"import os; os._exit({code})")

    def test_exec_dotnet_test_finds_its_testresults_folder(self):
        # The test runsettings logs to TestResults/godot_test.log; Godot 4.7.1 segfaults at launch when that
        # folder is missing (RotatedFileLogger::rotate_file), so the first run in a fresh root crashed.
        with tempfile.TemporaryDirectory() as tmp:
            base, repo, env = self.planted(tmp)
            fake = base / "seen" / "dotnet.cmd"
            fake.parent.mkdir()
            fake.write_text('@if exist "%~dp0..\\repo\\TestResults\\" (exit /b 0) else (exit /b 7)\r\n')
            result = self.launch(base, env, "-Exec", "-Repo", str(repo), "-Label", "testresults", str(fake), "test")
            self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_exec_native_access_violation_exits_128_plus_sigsegv_and_is_named(self):
        result = self._run_exec(-1073741819)
        self.assertEqual(139, result.returncode, result.stdout + result.stderr)
        self.assertIn("NATIVE_CRASH ntstatus=0xC0000005 signal=11", result.stdout)

    def test_exec_unmapped_ntstatus_keeps_its_code_and_is_named(self):
        result = self._run_exec(-1073741515)
        self.assertEqual(0xC0000135, result.returncode, result.stdout + result.stderr)
        self.assertIn("NATIVE_CRASH ntstatus=0xC0000135 signal=unmapped", result.stdout)

    def test_exec_success_and_ordinary_failure_exits_pass_through(self):
        for code in (0, 1, 3):
            result = self._run_exec(code)
            self.assertEqual(code, result.returncode, result.stdout + result.stderr)
            self.assertNotIn("NATIVE_CRASH", result.stdout)


if __name__ == "__main__":
    unittest.main()
