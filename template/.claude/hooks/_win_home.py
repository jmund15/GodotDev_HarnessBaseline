"""A per-user home Windows PowerShell can resolve.

Windows PowerShell 5.1 (`powershell.exe`) builds `[Environment]::GetFolderPath('LocalApplicationData')` from the
process's `USERPROFILE` (`<USERPROFILE>\\AppData\\Local`), never from `LOCALAPPDATA`. Where that folder does not
exist it returns '', and the module-analysis cache it writes once a module scan has run for about 10 s
(`Microsoft\\Windows\\PowerShell\\ModuleAnalysisCache`) lands relative to the spawn's cwd, a checkout's root. `pwsh`
7 creates the folder itself and never leaks. So a `USERPROFILE` a proof or a tool plants must carry `AppData\\Local`
and `AppData\\Roaming` under it:

- `layout(home)` is the environment for a planted home (the proof runner's).
- `spawn_env(env)` is a spawn's environment with the folder in place under whatever `USERPROFILE` it already holds,
  for a spawn of `powershell.exe` whose env a caller or a test may have planted.
"""
import os


def _make(home):
    for sub in (("AppData", "Local"), ("AppData", "Roaming")):
        try:
            os.makedirs(os.path.join(home, *sub), exist_ok=True)
        except OSError:
            pass


def layout(home):
    """The home, app-data and config variables for `home`, with its `AppData` folders made (Windows only)."""
    if os.name == "nt":
        _make(home)
    return {"HOME": home, "USERPROFILE": home, "APPDATA": os.path.join(home, "AppData", "Roaming"),
            "LOCALAPPDATA": os.path.join(home, "AppData", "Local"), "XDG_CONFIG_HOME": home}


def spawn_env(env=None):
    """A copy of `env` (default `os.environ`) whose `USERPROFILE` holds `AppData` folders, made when absent."""
    out = dict(os.environ if env is None else env)
    if os.name == "nt" and out.get("USERPROFILE"):
        _make(out["USERPROFILE"])
    return out
