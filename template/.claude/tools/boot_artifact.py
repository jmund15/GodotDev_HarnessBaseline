"""Share one boot of a tree across the commands that need it.

Usage:
    boot_artifact.py lookup --path <checkout> --scene <res://....tscn | main>
    boot_artifact.py record --path <checkout> --scene <scene> --log <file>
        --verdict BOOTED|LAUNCH_FAILED|BOOT_EXCEPTION [--base <sha> --correlated <json file>]
        [--digest <the digest lookup printed before the boot>]

lookup exits 0 and prints the artifact JSON when a boot of this exact tree and
scene exists, 1 and prints `none: digest=<d> scene=<s>` when none does (boot,
then record), and 2 when the checkout cannot name its tree (boot; never skip the
boot because of it).

record exits 0 and prints the artifact path, or 2 and names what it refused:
a missing log, an unreadable --correlated, an unnamed tree, or a stale build.
A build is stale when the assembly the engine loads
(`.godot/mono/temp/bin/Debug/<project/assembly_name>.dll`) is missing or older
than the newest `.cs` in the tree (tracked, submodules included, or untracked
and not ignored); a boot of a stale build ran other code than the tree names.

The tree digest is the regression gate's (`Get-TreeDigest` in
scripts/TreeDigest.ps1), so a boot and a gate verdict name a tree the same way.
The digest excludes `.claude/`, so an edit there keeps a hit.

An artifact is trusted only when its digest equals the current one, its
copied log still exists and its recorded build was not older than its sources. Read `correlated` only when `base` equals your own
merge-base; otherwise correlate `groups` yourself, with no new boot.
"""
from __future__ import annotations

import sys as _cli_usage_sys
from pathlib import Path as _cli_usage_path
_cli_usage_sys.path.insert(0, str(_cli_usage_path(__file__).resolve().parent))
from cli_usage import usage

import argparse
import datetime
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

CLAUDE = Path(__file__).resolve().parents[1]
TREE_DIGEST = CLAUDE / "scripts" / "TreeDigest.ps1"
LOG_ANALYZER = CLAUDE / "hooks" / "analyze_godot_logs.py"
VERDICTS = ("BOOTED", "LAUNCH_FAILED", "BOOT_EXCEPTION")
MAIN_SCENE = re.compile(r'^run/main_scene="([^"]+)"', re.M)
ASSEMBLY_NAME = re.compile(r'^project/assembly_name="([^"]+)"', re.M)


class ArtifactError(Exception):
    pass


def tree_digest(checkout: Path) -> tuple[str, str]:
    quoted = str(checkout).replace("'", "''")
    script = f". '{TREE_DIGEST}'; $r = Get-TreeDigest -Repo '{quoted}'; $r.digest; $r.head"
    try:
        out = subprocess.run(["pwsh", "-NoProfile", "-Command", script],
                             capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ArtifactError(f"tree digest did not run: {exc}")
    lines = [ln.strip() for ln in out.stdout.splitlines() if ln.strip()]
    if out.returncode != 0 or len(lines) != 2:
        raise ArtifactError(f"no tree digest for {checkout}")
    return lines[0], lines[1]


def project_text(checkout: Path, purpose: str) -> str:
    try:
        return (checkout / "project.godot").read_text(encoding="utf-8")
    except OSError:
        raise ArtifactError(f"cannot {purpose}: no project.godot in {checkout}")


def resolve_scene(checkout: Path, scene: str) -> str:
    if scene != "main":
        return scene
    text = project_text(checkout, "resolve `main`")
    found = MAIN_SCENE.search(text)
    if not found:
        raise ArtifactError(f"cannot resolve `main`: no run/main_scene in {checkout}/project.godot")
    return found.group(1)


def source_files(checkout: Path) -> list[str]:
    names: list[str] = []
    for args in (["--recurse-submodules"], ["--others", "--exclude-standard"]):
        out = subprocess.run(["git", "-C", str(checkout), "ls-files", "-z", *args, "--", "*.cs"],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if out.returncode != 0:
            raise ArtifactError(f"cannot list sources in {checkout}: {out.stderr.strip()[:200]}")
        names += [n for n in out.stdout.split("\0") if n and not n.startswith(".claude/")]
    return names


def build_state(checkout: Path) -> dict:
    found = ASSEMBLY_NAME.search(project_text(checkout, "name the built assembly"))
    if not found:
        raise ArtifactError(f"cannot name the built assembly: no project/assembly_name in {checkout}/project.godot")
    dll = checkout.resolve() / ".godot" / "mono" / "temp" / "bin" / "Debug" / f"{found.group(1)}.dll"
    if not dll.is_file():
        raise ArtifactError(f"no built assembly at {dll}: build, boot again, then record")
    newest, newest_mtime = "", 0.0
    for name in source_files(checkout):
        try:
            mtime = (checkout / name).stat().st_mtime
        except OSError:
            continue
        if mtime > newest_mtime:
            newest, newest_mtime = name, mtime
    state = {"assembly": str(dll), "assemblyMtime": dll.stat().st_mtime,
             "newestSource": newest, "newestSourceMtime": newest_mtime}
    if not fresh(state):
        raise ArtifactError(f"stale build: {dll} is older than {newest}; build, boot again, then record")
    return state


def fresh(build: object) -> bool:
    return isinstance(build, dict) and build["assemblyMtime"] >= build["newestSourceMtime"]


def main_checkout(checkout: Path) -> Path:
    out = subprocess.run(["git", "-C", str(checkout), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if out.returncode != 0 or not out.stdout.strip():
        raise ArtifactError(f"{checkout} is not a git checkout")
    return Path(out.stdout.strip()).parent


def scene_slug(scene: str) -> str:
    stem = scene.removeprefix("res://")
    stem = re.sub(r"\.[^./]+$", "", stem)
    return stem.replace("/", "_")


def artifact_paths(main: Path, digest: str, scene: str) -> tuple[Path, Path]:
    folder = main / ".claude" / "scratch" / "boot" / digest
    slug = scene_slug(scene)
    return folder / f"{slug}.json", folder / f"{slug}.log"


def lookup(args) -> int:
    checkout = Path(args.path)
    digest, _head = tree_digest(checkout)
    scene = resolve_scene(checkout, args.scene)
    json_path, _log = artifact_paths(main_checkout(checkout), digest, scene)
    try:
        art = json.loads(json_path.read_text(encoding="utf-8"))
        hit = art["digest"] == digest and art.get("scene") == scene and Path(art["log"]).is_file() and fresh(art.get("build"))
    except (OSError, ValueError, KeyError, TypeError):
        hit = False
    if not hit:
        print(f"none: digest={digest} scene={scene}")
        return 1
    print(json.dumps(art, indent=2))
    return 0


def log_groups(log: Path) -> dict:
    out = subprocess.run([sys.executable, str(LOG_ANALYZER), "--json", "--mode", "summary", str(log)],
                         capture_output=True, text=True, stdin=subprocess.DEVNULL)
    try:
        return json.loads(out.stdout)
    except ValueError:
        raise ArtifactError(f"analyze_godot_logs.py returned no JSON for {log}: {out.stderr.strip()[:200]}")


def record(args) -> int:
    checkout = Path(args.path)
    source = Path(args.log)
    if not source.is_file():
        raise ArtifactError(f"log not found: {source}")
    correlated = None
    if args.correlated:
        try:
            correlated = json.loads(Path(args.correlated).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ArtifactError(f"--correlated is not readable JSON: {exc}")
    digest, head = tree_digest(checkout)
    if args.digest and args.digest != digest:
        raise ArtifactError(f"the tree changed since the boot began: it started at digest {args.digest}, it is now "
                            f"{digest}; boot again, then record")
    scene = resolve_scene(checkout, args.scene)
    json_path, log_path = artifact_paths(main_checkout(checkout), digest, scene)
    build = build_state(checkout)
    if build["assemblyMtime"] > source.stat().st_mtime:
        raise ArtifactError(f"the assembly {build['assembly']} was rebuilt after {source} was last written; "
                            "boot again, then record")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, log_path)
    art = {
        "digest": digest,
        "head": head,
        "scene": scene,
        "log": str(log_path),
        "verdict": args.verdict,
        "build": build,
        "groups": log_groups(log_path),
        "base": args.base,
        "correlated": correlated,
        "recordedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
    }
    json_path.write_text(json.dumps(art, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(str(json_path))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=usage(__doc__), formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("lookup", "record"):
        p = sub.add_parser(name)
        p.add_argument("--path", required=True)
        p.add_argument("--scene", required=True)
    rec = sub.choices["record"]
    rec.add_argument("--log", required=True)
    rec.add_argument("--verdict", required=True, choices=VERDICTS)
    rec.add_argument("--base")
    rec.add_argument("--correlated")
    rec.add_argument("--digest", help="the digest `lookup` printed before the boot: refuse when the tree has changed since")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return lookup(args) if args.cmd == "lookup" else record(args)
    except ArtifactError as exc:
        advice = "; boot the scene, do not skip" if args.cmd == "lookup" else ""
        print(f"boot_artifact: {exc}{advice}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
