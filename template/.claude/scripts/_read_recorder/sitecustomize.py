"""What the runner records from inside a proof's Python processes: each unittest case's verdict, for its case
receipt (`attempt._case_receipts`), and what the process reads, for the harness pass cache's observed key
(`harness_tests._PassCache`).

`HARNESS_CASE_OUTCOMES` names a folder: each process appends to `<folder>/<pid>.jsonl` one empty row when this
loads, then one `{case, file, status}` row per verdict a case's result object is given, so nothing a case prints
reaches its receipt. Only the run's own cases are recorded: a case another case runs, in this process or a child
it spawns, is that case's own machinery.

The read recorder is active only when `HARNESS_READ_LOG` names a directory: the runner sets it, with this
directory first on
`PYTHONPATH` and named by `HARNESS_READ_RECORDER`, for a Python proof and every Python child that inherits the
environment. A proof that builds a child's own `PYTHONPATH` keeps `HARNESS_READ_RECORDER` first on it; the
sitecustomize this one shadows still runs. Each process appends
one JSON line per new event to `<dir>/<pid>.jsonl`, so a child killed mid-run still leaves what it read:
`["r"|"w", path]` for a file open, `["l", path]` for a directory listing other than the importer's,
`["p", path]` for an existence probe or a path an import could resolve to, `["t", path]` for an `os.stat` or `os.lstat`
(a size, a time, a listing), and `["s", {argv, cwd, recorded, genv}]` for a spawned process, where `recorded` says whether the
child loads this recorder with a log this process's events join (the same folder, or one under `<log>/nested`, where a
runner this process runs puts its proof's log; Python imports only the first sitecustomize on its path, past one that
starts the next, as the slot bootstrap's does) and `genv` is the `GIT_*` environment the child starts with."""
import json
import os
import sys

_LOG = os.environ.get("HARNESS_READ_LOG")
_HERE = os.path.dirname(os.path.abspath(__file__))

if _LOG:
    # A pass with no events has two causes a reader cannot tell apart without this file: the recorder never
    # loaded, or it loaded and recorded nothing. The beacon names the one that happened.
    try:
        os.makedirs(_LOG, exist_ok=True)
        with open(os.path.join(_LOG, "%d.beacon" % os.getpid()), "w", encoding="utf-8") as _beacon:
            _beacon.write(json.dumps({"recorder": "python", "log": _LOG, "pid": os.getpid(),
                                      "cwd": os.getcwd(), "pythonpath": sys.path[:3],
                                      "read_log": os.environ.get("HARNESS_READ_LOG")}) + "\n")
    except Exception:
        pass

    import threading

    _probing = threading.local()
    _seen = set()
    _fh = None

    def _emit(kind, value):
        global _fh
        key = (kind, value if isinstance(value, str) else json.dumps(value, sort_keys=True))
        if key in _seen:
            return
        _seen.add(key)
        try:
            if _fh is None:
                os.makedirs(_LOG, exist_ok=True)
                _fh = open(os.path.join(_LOG, "%d.jsonl" % os.getpid()), "a", encoding="utf-8", buffering=1)
            _fh.write(json.dumps([kind, value]) + "\n")
        except Exception:
            pass

    def _abs(path):
        try:
            return os.path.abspath(os.fsdecode(path))
        except Exception:
            return None

    def _importer_listing():
        """The importer lists each sys.path directory it searches; that is not the proof reading it."""
        frame = sys._getframe(2)
        return frame is not None and "importlib._bootstrap" in frame.f_code.co_filename

    def _import_candidates(name, search):
        """Probe where an import could resolve, so a module appearing there (or shadowing) changes the key."""
        if not isinstance(name, str) or not name:
            return
        rel = name.replace(".", os.sep)
        for folder in search or ():
            if isinstance(folder, str) and folder:
                for candidate in (rel + ".py", rel):
                    p = _abs(os.path.join(folder, candidate))
                    if p:
                        _emit("p", p)

    def _hook(event, args):
        try:
            if event == "open":
                path, mode = args[0], args[1]
                if isinstance(path, int):
                    return
                p = _abs(path)
                if p and not p.startswith(_LOG):
                    _emit("w" if mode and any(c in str(mode) for c in "wax+") else "r", p)
            elif event == "_winapi.CopyFile2":
                # shutil.copy2 and copytree on Windows: a copy that raises no `open` event.
                for kind, path in (("r", args[0]), ("w", args[1])):
                    p = _abs(path)
                    if p and not p.startswith(_LOG):
                        _emit(kind, p)
            elif event in ("os.listdir", "os.scandir"):
                if _importer_listing():
                    return
                p = _abs(args[0] if args and args[0] is not None else ".")
                if p:
                    _emit("l", p)
            elif event == "import":
                _import_candidates(args[0], args[2])
            elif event == "subprocess.Popen":
                argv = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
                env = args[3] if len(args) > 3 else None
                inherits = env is None or (_followed(env.get("HARNESS_READ_LOG"))
                                           and _customizer(env.get("PYTHONPATH")) == os.path.normcase(_HERE))
                _emit("s", {"argv": [os.fsdecode(a) if isinstance(a, (str, bytes, os.PathLike)) else str(a) for a in argv],
                            "cwd": _abs(args[2]) if len(args) > 2 and args[2] is not None else os.getcwd(),
                            "recorded": inherits,
                            "genv": {os.fsdecode(k): os.fsdecode(v) for k, v in (env if env is not None else os.environ).items()
                                     if os.fsdecode(k).upper().startswith("GIT_")}})
        except Exception:
            pass

    def _followed(log):
        """True when a child logging to `log` is one the runner reads back with this process's events: the same
        folder, or one under `<this log>/nested`, where a runner this process runs puts its proof's log."""
        if not log:
            return False
        if log == _LOG:
            return True
        folder = os.path.dirname(os.path.abspath(log))
        return os.path.basename(folder) == "nested" and \
            os.path.normcase(os.path.dirname(folder)) == os.path.normcase(os.path.abspath(_LOG))

    _chains = {}

    def _starts_next(entry):
        """True when `entry` is a slot bootstrap whose sitecustomize starts the next one on the path
        (`_previous_startup`), so a recorder behind it still loads. A stale copy without it hides the recorder. The
        file is read once per folder, and only for a folder named `_slot_bootstrap`: a sandboxed child audits every
        open, so the check reads nothing for the recorder's own folder or any other."""
        if os.path.basename(os.path.normpath(entry)) != "_slot_bootstrap":
            return False
        if entry not in _chains:
            try:
                with open(os.path.join(entry, "sitecustomize.py"), encoding="utf-8") as fh:
                    _chains[entry] = any(line.startswith("def _previous_startup") for line in fh)
            except (OSError, UnicodeDecodeError):
                _chains[entry] = False
        return _chains[entry]

    def _customizer(pythonpath, isfile=os.path.isfile):
        """The `PYTHONPATH` entry whose sitecustomize Python imports and that does not hand over to the next one:
        the first that holds one, past each slot bootstrap that starts the next."""
        for entry in str(pythonpath or "").split(os.pathsep):
            if entry and isfile(os.path.join(entry, "sitecustomize.py")) and not _starts_next(entry):
                return os.path.normcase(os.path.abspath(entry))
        return None

    def _probe(original):
        def probe(path, *rest, **kw):
            if isinstance(path, (str, bytes, os.PathLike)):
                p = _abs(path)
                if p:
                    _emit("p", p)
            _probing.depth = getattr(_probing, "depth", 0) + 1
            try:
                return original(path, *rest, **kw)
            finally:
                _probing.depth -= 1
        return probe

    # `pathlib`'s exists/is_file/is_dir route through these.
    for _name in ("exists", "isfile", "isdir", "lexists"):
        setattr(os.path, _name, _probe(getattr(os.path, _name)))

    def _stat(original):
        """A stat observes a size, a time or a listing, which a presence probe does not key: `["t", path]`."""
        def stat(path, *rest, **kw):
            if not getattr(_probing, "depth", 0) and isinstance(path, (str, bytes, os.PathLike)):
                p = _abs(path)
                if p and not p.startswith(_LOG):
                    _emit("t", p)
            return original(path, *rest, **kw)
        return stat

    # Stdlib code tests `os.stat` by identity (`os.stat in os.supports_dir_fd`): the wrapper joins each such set.
    for _name in ("stat", "lstat"):
        _original = getattr(os, _name)
        _wrapper = _stat(_original)
        for _set in (os.supports_dir_fd, os.supports_fd, os.supports_follow_symlinks):
            if _original in _set:
                _set.add(_wrapper)
        setattr(os, _name, _wrapper)

    sys.addaudithook(_hook)


def retarget(log_dir):
    """Send this process's later events, and every child's that inherits the environment, to `log_dir`;
    False when recording is off. A case pool's worker calls it before its case runs, so each case's reads
    land in their own folder while what the worker loaded before stays with the proof's."""
    global _LOG, _fh, _seen
    if not _LOG:
        return False
    if _fh is not None:
        try:
            _fh.close()
        except Exception:
            pass
    _LOG, _fh, _seen = log_dir, None, set()
    os.environ["HARNESS_READ_LOG"] = log_dir
    return True


def _record_cases(folder):
    """Wrap `TestCase.run`, which every runner of a `TestCase` goes through (unittest, pytest, `_case_pool`), and
    note what its result object is told. The file calls are bound now, so a case that mocks them still reports."""
    import threading
    import unittest

    open_, write, close, dumps = os.open, os.write, os.close, json.dumps
    path = os.path.join(folder, "%d.jsonl" % os.getpid())
    original, active, running = unittest.TestCase.run, threading.local(), []
    verdicts = {"addSuccess": "pass", "addFailure": "fail", "addError": "fail", "addSubTest": "fail",
                "addUnexpectedSuccess": "fail", "addSkip": "uncovered", "addExpectedFailure": "uncovered"}

    def emit(row):
        try:
            handle = open_(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
            try:
                write(handle, (dumps(row) + "\n").encode("utf-8"))
            finally:
                close(handle)
        except OSError:
            pass

    def tap(case, name, method):
        def told(test, *args, **kwargs):
            # `addSubTest(test, subtest, err)` reports a passing subtest too, with no error. A skipped subtest
            # reaches `addSkip` as its own object, which names its case.
            passing_subtest = name == "addSubTest" and args[-1] is None
            if not passing_subtest and (test is case or getattr(test, "test_case", None) is case):
                source = getattr(sys.modules.get(type(case).__module__), "__file__", None)
                if source:
                    emit({"case": case.id(), "file": os.path.abspath(source), "status": verdicts[name]})
            return method(test, *args, **kwargs)
        return told

    def run(case, result=None):
        if getattr(active, "case", False) or result is None:
            return original(case, result)
        held = dict(getattr(result, "__dict__", {}))
        tapped = [name for name in verdicts if hasattr(result, name)]
        for name in tapped:
            setattr(result, name, tap(case, name, getattr(result, name)))
        # A child spawned while a case runs inherits no record folder.
        running.append(case)
        os.environ.pop("HARNESS_CASE_OUTCOMES", None)
        active.case = True
        try:
            return original(case, result)
        finally:
            active.case = False
            running.pop()
            if not running:
                os.environ["HARNESS_CASE_OUTCOMES"] = folder
            for name in tapped:
                if name in held:
                    setattr(result, name, held[name])
                else:
                    delattr(result, name)

    unittest.TestCase.run = run
    emit({})


if os.environ.get("HARNESS_CASE_OUTCOMES"):
    _record_cases(os.environ["HARNESS_CASE_OUTCOMES"])


def _run_shadowed():
    """Run the sitecustomize this one shadows, the next on `sys.path`, so a proof's own still loads. It sees the
    interpreter's own `sys.argv`, as the site module gives it: `runpy` would swap `sys.argv[0]` for the shadow's
    path, and a shadow that reads the command line would then see the wrong one."""
    here, past = os.path.normcase(_HERE), False
    for entry in sys.path:
        folder = os.path.normcase(os.path.abspath(entry or "."))
        if not past:
            past = folder == here
        elif os.path.isfile(os.path.join(folder, "sitecustomize.py")):
            path = os.path.join(folder, "sitecustomize.py")
            with open(path, encoding="utf-8") as shadow:
                code = compile(shadow.read(), path, "exec")
            exec(code, {"__name__": "sitecustomize", "__file__": path})  # noqa: S102 - the site module's own import
            return


_run_shadowed()
