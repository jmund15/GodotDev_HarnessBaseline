"""Resolve agent-owned engine data; shared by shell, PowerShell and MCP launchers.

With --engine it first refuses an engine whose version is not the one the project's csproj pins, because a Godot of
another version rewrites the project's files when it opens it. An agent data folder is named by the checkout's folder
name and a hash of its whole path, and records that path, so RuntimeSlots.ps1 Remove-OrphanEngineData can remove it
once the checkout is gone."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from cli_usage import usage


SDK_PIN = re.compile(r'Godot\.NET\.Sdk/(\d+)\.(\d+)(?:\.(\d+))?')
# RuntimeSlots.ps1 reads and writes the same file.
RECORD = 'harness_checkouts.txt'


def _reported_version(engine):
    try:
        done = subprocess.run([str(engine), '--version'], capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as error:
        return f'no answer to --version: {error}'
    return done.stdout


def require_project_engine(project, engine, ask=_reported_version, tell=None):
    """Raise ValueError unless `engine` is the version a csproj in `project` pins. A folder that pins none takes any.

    `tell(pin, version)` receives the pin as written and the engine's version less its channel, '' when unreadable."""
    pins = [m for path in sorted(Path(project).glob('*.csproj'))
            if (m := SDK_PIN.search(path.read_text(encoding='utf-8', errors='replace')))]
    if not pins:
        return
    want = '.'.join(part or '0' for part in pins[0].groups())
    said = ask(engine)
    found = re.search(r'^(\d+)\.(\d+)(?:\.(\d+))?\.', said, re.M)
    have = '.'.join(part or '0' for part in found.groups()) if found else ''
    if tell:
        tell(pins[0].group(0).split('/')[1], found.group(0).rstrip('.') if found else '')
    if have != want:
        raise ValueError(f'this project pins Godot {want}, and this machine\'s engine is {have or "unreadable"} ({engine}). '
                         + (f'It said: {said.strip()[:300]}. ' if said.strip() and not have else '') +
                         f'Opening the project would rewrite its files. Install Godot {want} and point GODOT_BIN at it '
                         '(/workstation_setup, toolchain step T2).')


def isolation(repo, env=None, platform=None):
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    if platform not in ('win32', 'linux'):
        raise ValueError(f'Unsupported engine data isolation platform: {platform}')
    windows = platform == 'win32'
    key = 'APPDATA' if windows else 'XDG_DATA_HOME'
    if env.get('ENGINE_OWNER_USERDATA') == '1':
        base = env.get(key) or (str(Path.home() / '.local/share') if not windows else '')
        if not base:
            raise ValueError('APPDATA is required for owner user data')
    else:
        local = env.get('LOCALAPPDATA') if windows else str(Path.home() / '.local/share')
        if not local:
            raise ValueError('LOCALAPPDATA is required; refusing owner user data')
        root = Path(repo).resolve()
        leaf = '%s-%s' % (root.name if (root / '.git').is_file() else 'main',
                          hashlib.sha1(os.path.normcase(str(root)).encode('utf-8')).hexdigest()[:8])
        base = str(Path(local) / '{{PROJECT_NAME}}/agent-appdata' / leaf)
    base = base.replace('\\', '/').rstrip('/')
    userdir = base + ('/Godot' if windows else '/godot') + '/app_userdata/{{PROJECT_NAME}}'
    return {key: base, 'USERDIR': userdir}


def record_checkout(repo, values, env=None):
    """Name `repo` in the data folder of `values` (isolation's answer). The owner's own data is never recorded."""
    env = os.environ if env is None else env
    if env.get('ENGINE_OWNER_USERDATA') == '1':
        return
    folder = Path(values.get('APPDATA') or values['XDG_DATA_HOME'])
    checkout = str(Path(repo).resolve())
    try:
        folder.mkdir(parents=True, exist_ok=True)
        record = folder / RECORD
        if not record.is_file() or checkout not in record.read_text(encoding='utf-8-sig').splitlines():
            with open(record, 'a', encoding='utf-8', newline='\n') as out:
                out.write(checkout + '\n')
    except OSError:
        pass  # a folder with no record is never removed


def main():
    parser = argparse.ArgumentParser(description=usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--repo', required=True)
    parser.add_argument('--shell', action='store_true')
    parser.add_argument('--engine', help='refuse this engine unless the project pins its version')
    parser.add_argument('--project', help='the project the engine opens (default: --repo)')
    args = parser.parse_args()
    try:
        if args.engine is not None:
            # A --shell caller evaluates stdout on every launch and reads no versions.
            tell = None if args.shell else lambda pin, have: print(f'engine_userdata: pin={pin} engine={have}',
                                                                   file=sys.stderr)
            require_project_engine(args.project or args.repo, args.engine, tell=tell)
        values = isolation(args.repo)
    except ValueError as error:
        parser.exit(1, f'engine_userdata: {error}\n')
    record_checkout(args.repo, values)
    if args.shell:
        print('\n'.join(f'export {key}={shlex.quote(value)}' for key, value in values.items()))
    else:
        print(json.dumps(values))


if __name__ == '__main__':
    main()
