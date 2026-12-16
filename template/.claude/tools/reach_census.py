#!/usr/bin/env python3
"""Census of how doctrine and reference text reaches a context window, read from session transcripts.

Usage: python3 .claude/tools/reach_census.py <misses|report|manifest>
           [--roots DIR ...] [--project ROOT] [--sessions FILE] [--since YYYY-MM-DD] [--json]
           [--log FILE] [--repo DIR] [--commit REV]

  misses      from the observer log (`--log`, default the hooks' state dir) per key: committing calls, those with
              every declared unit in context (delivered before effect), misses, and the windows facing the key. A unit
              counts under the keys it declares (a launch row holds companion and `artifact:` keys). The observer logs
              no key that declares no unit.
  report      `misses` joined to transcripts: adds late deliveries (an artifact written between a unit's injection
              and the launch, design U1) and over-match (windows with an injection and no committing call).
  manifest    `--commit REV`: the commit's fenced `reach` block checked against the tree it holds; exit 1 on a defect.

The four study subcommands (`windows`, `denies`, `edit-reads`, `precursors`) are retired: they served one delivery
study. The three above read the observer's rows, which stay the standing measure of delivery.

Transcripts come from `guard_denials.default_roots` (or `--roots`) walked by `guard_denials.transcript_paths`,
kept to this project and its worktrees (`--project` names another). `--sessions` reads transcript paths from a file
instead (`report`). A compaction is a boundary `_compaction_record` counts, the definition the hooks use. Coverage (missing
roots, unreadable and unparseable transcripts) prints beside every series.
A transcript that fails to read part way contributes nothing to any count and shows once under `unreadable`.
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(os.path.dirname(HERE), 'hooks')
for _path in (HERE, HOOKS):
    if _path not in sys.path:
        sys.path.insert(0, _path)
import _checkout_root  # noqa: E402
import _compaction_record  # noqa: E402
import guard_denials  # noqa: E402
from _reach_unit import unit_paths  # noqa: E402


def new_coverage():
    return {'files': 0, 'read': 0, 'cached': 0, 'unparseable': 0, 'unreadable': 0, 'roots': 0, 'gaps': []}


def utc_day_start(day):
    return datetime.datetime.fromisoformat(day).replace(tzinfo=datetime.timezone.utc).timestamp()


def project_slug(root):
    return re.sub(r'[^A-Za-z0-9]', '-', os.path.abspath(root))


def default_project():
    """The slug of the project's main checkout at this harness root's depth: a linked worktree's transcripts live in
    folders named `<slug>--...`, so the main checkout's slug keeps them all."""
    start = _checkout_root.harness_root()
    try:
        found = _checkout_root.layout(start)
    except (OSError, subprocess.SubprocessError):
        found = None
    return project_slug(_checkout_root.main_root(found, start))


def in_project(paths, roots, slug):
    """The paths whose folder under one of `roots` is the project's own (`slug`) or a linked worktree's (`slug--...`)."""
    kept = []
    for path in paths:
        for root in roots:
            try:
                rel = os.path.relpath(path, root)
            except ValueError:  # the path is on another drive than this root
                continue
            if rel == '..' or rel.startswith('..' + os.sep) or os.path.isabs(rel):
                continue
            top = rel.split(os.sep)[0]
            if top == slug or top.startswith(slug + '--'):
                kept.append(path)
            break  # the path lies under this root: a later root gives no second verdict
    return kept


def select(roots, project, since=None, walked=None, coverage=None):
    """(transcript paths, coverage): every transcript under `roots` (kept to `project` when given) modified on or
    after `since`, and what the walk could not reach. A caller that also needs the full list walks once and passes
    that `guard_denials.transcript_paths` result as `walked` with the `coverage` the walk filled."""
    coverage = coverage if coverage is not None else new_coverage()
    found = guard_denials.transcript_paths(roots, coverage) if walked is None else walked
    if project:
        found = in_project(found, roots, project)
    floor = utc_day_start(since) if since else None
    paths = []
    for path in found:
        try:
            stamp = os.stat(path).st_mtime
        except OSError:
            coverage['unreadable'] += 1
            continue
        if floor is None or stamp >= floor:
            paths.append(path)
    return paths, coverage


def lines_of(path):
    """Each line of a transcript."""
    with open(path, encoding='utf-8', errors='replace') as handle:
        for line in handle:
            yield line


def parse(line):
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def indexed_events(path):
    """(line number, kind, payload) in file order: ('boundary', None) at each compaction `_compaction_record` counts,
    ('row', row) for each line that holds a tool use or result, ('inject', texts) for a hook's added context. The
    boundary is the hooks' own definition: a sidechain boundary or a quoted subtype is none."""
    reader = _compaction_record.SCANNER
    state = reader.initial()
    for index, line in enumerate(lines_of(path), 1):
        before = state['count']
        reader.feed(state, index, line)
        if state['count'] != before:
            yield index, 'boundary', None
        elif '"tool_use"' in line or '"tool_result"' in line:
            row = parse(line)
            if row is not None:
                yield index, 'row', row
        elif 'hook_additional_context' in line:
            row = parse(line)
            attached = row.get('attachment') if row else None
            if isinstance(attached, dict) and attached.get('type') == 'hook_additional_context':
                body = attached.get('content')
                yield index, 'inject', [t for t in (body if isinstance(body, list) else [body]) if isinstance(t, str)]


def parts(row):
    content = (row.get('message') or {}).get('content')
    return [part for part in content if isinstance(part, dict)] if isinstance(content, list) else []


def norm(path):
    return str(path or '').replace('\\', '/')


# ---- misses, report, manifest ----------------------------------------------------------------------------------------
# The hooks' own predicates decide every fact here: `_reach_artifact` says what an artifact write is, `_reach` what a
# declared key and an injected unit are. A transcript row is read by them, never by a second reading of its words.

DELIVERIES = ('body', 'rail', 'tool')
REACH_BLOCK = re.compile(r'^```reach[ \t]*\r?\n(.*?)^```[ \t]*\r?$', re.M | re.S)
PROOF_REQUIRED_KINDS = ('companion', 'artifact', 'path', 'read', 'event')


def _parsed_jobs_file(target, text):
    """Whether `text` is a jobs or args file the fan-out's own reader (`sidecar_fanout.parse_jobs`) takes."""
    if not target.lower().endswith('.json'):
        return False
    try:
        spec = json.loads(text)
        import sidecar_fanout
        listed, _shared, _spill = sidecar_fanout.parse_jobs(spec, '<artifact>')
    except Exception:  # noqa: BLE001 - any other JSON is no jobs file
        return False
    return bool(listed)


RANK = ('', 'file', 'fields')


def _artifact_kind(target, text):
    import _reach_artifact
    return 'fields' if _reach_artifact.fields(target, text) else 'file' if _parsed_jobs_file(target, text) else ''


def _read_now(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as handle:
            return handle.read()
    except OSError:
        return None


def _shell_artifact_write(args, known, cwd):
    """The kind of the strongest artifact a Bash command writes (`_reach_artifact.shell_writes`, the hook's own reader).
    A transcript keeps the command, not the file it left, so a written file is judged on the heredoc text of the
    command that wrote it (exact for `cat > f <<EOF`), else on the file as it stands now."""
    import _reach_artifact
    try:
        written = _reach_artifact.shell_writes(args.get('command'), cwd or '.')
    except Exception:  # noqa: BLE001 - a command the shell walk cannot read writes nothing it can name
        return ''
    best = ''
    for target, heredocs in written:
        kind = _artifact_kind(target, heredocs) if heredocs else ''
        if kind != 'fields':
            now = _read_now(target)
            kind = max(kind, _artifact_kind(target, now) if now is not None else '', key=RANK.index)
        if kind:
            known[target] = kind
            best = max(best, kind, key=RANK.index)
    return best


def artifact_write(name, args, known, cwd=None):
    """'fields' when a Write or Edit call, or a Bash command, writes text the artifact seam gives at least one
    `artifact:` field (`_reach_artifact.fields`: what an `artifact:` key can inject on), 'file' when it writes a
    dispatch artifact that declares none (a jobs file the fan-out parses), else ''. An Edit carries a fragment, so an
    Edit of a path an earlier write of this transcript made an artifact counts as that write did. `known` maps those
    paths to their kind. `cwd` is the directory a Bash command ran in."""
    if name == 'Bash':
        return _shell_artifact_write(args, known, cwd)
    if name not in ('Write', 'Edit'):
        return ''
    import _reach_artifact
    target = norm(args.get('file_path'))
    if not _reach_artifact.is_candidate(target):
        return ''
    if name == 'Edit' and target in known:
        return known[target]
    text = args.get('content') if name == 'Write' else args.get('new_string')
    text = text if isinstance(text, str) else ''
    kind = _artifact_kind(target, text)
    if kind:
        known[target] = kind
    return kind


def read_log(path):
    """The observer's rows (`_reach.observe`) from a `reach_log.jsonl`, in file order; a line that is no JSON object is
    skipped and a missing file holds none."""
    rows = []
    try:
        for line in lines_of(path):
            row = parse(line)
            if row is not None and isinstance(row.get('keys'), list):
                rows.append(row)
    except OSError:
        return []
    return rows


def key_name(key):
    return '%s:%s' % (key[0], key[1])


def _units_of(row, key=None):
    """The row's units under `key`: a unit that lists the keys it declares counts under those only; a unit that lists
    none (a row logged before units carried their keys) counts under every key of its row."""
    units = row.get('units') or []
    if key is None:
        return units
    return [unit for unit in units if not isinstance(unit.get('keys'), list) or list(key) in unit['keys']]


def row_status(row, key=None):
    """'no_units' when the row's keys (or `key`) declare nothing to deliver, 'delivered' when every such unit was in
    context at the call (delivered before effect), else 'miss'."""
    units = _units_of(row, key)
    if not units:
        return 'no_units'
    return 'delivered' if all(unit.get('in_context') for unit in units) else 'miss'


def _row_keys(row):
    return [key for key in row.get('keys', []) if isinstance(key, list) and len(key) == 2]


def new_key_entry():
    return {'calls': 0, 'delivered': 0, 'misses': 0, 'no_units': 0, 'late': 0, 'carried': 0,
            'over_match_windows': 0, 'windows': 0, 'miss_calls': []}


def miss_report(rows):
    """Per key (`kind:value`), from the observer rows alone (design §6 step 5): committing `calls`, those `delivered`
    before effect (`carried` counts those where a later event's value carried a unit, logged `late`: delivered, not
    missed), `misses`, rows that declared `no_units`, the distinct `windows` facing the key and each miss by its call. A unit counts under the keys it lists (`_units_of`)."""
    table, windows = {}, {}
    for row in rows:
        for key in _row_keys(row):
            status = row_status(row, key)
            name = key_name(key)
            entry = table.setdefault(name, new_key_entry())
            entry['calls'] += 1
            if status == 'delivered':
                entry['delivered'] += 1
                entry['carried'] += any(unit.get('late') for unit in _units_of(row, key))
            elif status == 'no_units':
                entry['no_units'] += 1
            else:
                entry['misses'] += 1
                entry['miss_calls'].append({
                    'session': row.get('session'), 'window': row.get('window'), 'agent': row.get('agent', ''),
                    'call': (row.get('call') or {}).get('id'), 'family': row.get('family'),
                    'missing': [u.get('path') for u in _units_of(row, key) if not u.get('in_context')]})
            windows.setdefault(name, set()).add((row.get('session'), row.get('agent', ''), row.get('window')))
    for name, entry in table.items():
        entry['windows'] = len(windows[name])
    return table


def file_timeline(path):
    """One transcript's positions for the join: `calls` (tool use id -> (window, line)), `injections` ((window, line,
    unit paths) for each hook-added context that holds a unit head) and `artifact_writes` ((window, line))."""
    out = {'calls': {}, 'injections': [], 'artifact_writes': []}
    window, known = 0, {}
    for index, kind, payload in indexed_events(path):
        if kind == 'boundary':
            window += 1
        elif kind == 'inject':
            units = [unit for text in payload for unit in unit_paths(text)]
            if units:
                out['injections'].append((window, index, units))
        else:
            for part in parts(payload):
                if part.get('type') != 'tool_use':
                    continue
                if part.get('id'):
                    out['calls'][part['id']] = (window, index)
                if artifact_write(part.get('name') or '', part.get('input') or {}, known, payload.get('cwd')):
                    out['artifact_writes'].append((window, index))
    return out


def _transcript_index(paths):
    """{(session, agent): path}: a main transcript is `<session>.jsonl`, a subagent's `<session>/subagents/agent-<id>.jsonl`,
    a Workflow agent's `<session>/subagents/workflows/<run>/agent-<id>.jsonl`."""
    index = {}
    for path in paths:
        parts_ = norm(path).split('/')
        stem = os.path.splitext(parts_[-1])[0]
        folders = parts_[:-1]
        if 'subagents' in folders and folders.index('subagents') >= 1:
            session = folders[folders.index('subagents') - 1]
            index[(session, stem[len('agent-'):] if stem.startswith('agent-') else stem)] = path
        else:
            index[(stem, '')] = path
    return index


def reach_report(rows, paths, coverage=None, declared_units=None):
    """`miss_report` joined to transcripts (design §6 step 5). Adds per key: `late`, a delivered committing call whose
    unit was injected earlier in its window with an artifact write between the injection and the call (U1), and
    `over_match_windows`, windows in which one of the key's units was injected and no committing call of the key
    followed. A key's units are those its rows name plus `declared_units` ({key name: [unit paths]}). A row whose
    transcript is not in `paths`, or whose call the transcript does not hold, is `unjoined` and adds to neither count;
    a transcript that cannot be read whole contributes nothing."""
    keys = miss_report(rows)
    units_of = {name: set(paths_) for name, paths_ in (declared_units or {}).items()}
    for row in rows:
        for key in _row_keys(row):
            units_of.setdefault(key_name(key), set()).update(u.get('path') for u in _units_of(row, key))
    index = _transcript_index(paths)
    timelines, unreadable = {}, set()
    for path in paths:
        try:
            timelines[path] = file_timeline(path)
        except OSError:
            unreadable.add(path)
            if coverage is not None:
                coverage['unreadable'] += 1
    committed, unjoined = {}, 0  # committed: (path, window) -> key names a joined row committed
    for row in rows:
        path = index.get((row.get('session'), row.get('agent', '')))
        line = timelines.get(path, {}).get('calls', {}).get((row.get('call') or {}).get('id')) if path else None
        if line is None:
            unjoined += 1
            continue
        window, call_at = line
        timeline = timelines[path]
        for key in _row_keys(row):
            held = {unit.get('path') for unit in _units_of(row, key) if unit.get('in_context')}
            injected = [at for w, at, units in timeline['injections']
                        if w == window and at < call_at and held & set(units)]
            late = bool(injected) and any(w == window and max(injected) < at < call_at
                                          for w, at in timeline['artifact_writes'])
            committed.setdefault((path, window), set()).add(key_name(key))
            if late and row_status(row, key) == 'delivered':
                keys[key_name(key)]['late'] += 1
    for path, timeline in timelines.items():
        for window in {w for w, _, _ in timeline['injections']}:
            injected = {unit for w, _, units in timeline['injections'] if w == window for unit in units}
            for name, entry in keys.items():
                if injected & units_of.get(name, set()) and name not in committed.get((path, window), set()):
                    entry['over_match_windows'] += 1
    return {'keys': keys, 'unjoined': unjoined}


def _git_text(repo, *args):
    """stdout of `git -C repo ...` when it exits 0, else None."""
    import _git_run
    done = _git_run.run(list(args), cwd=repo)
    return done.text if done.returncode == 0 else None


_STRING_LITERAL = re.compile(r"""'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`""")
# A slot a printf or format literal renders: `%d`/`%i` take an integer; `%s`, `%r`, `{...}` and `${...}` any text.
_SLOT = re.compile(r'%[-+ #0]*\d*(?:\.\d+)?(?P<kind>[dsri])|\$?\{[^{}]*\}')


def _template(literal):
    """The pattern a label rendered from `literal` matches whole, or None when the literal holds no slot."""
    out, at, slots = [], 0, 0
    for found in _SLOT.finditer(literal):
        out.append(re.escape(literal[at:found.start()]))
        out.append(r'-?\d+' if found.group('kind') in ('d', 'i') else r'.+')
        at, slots = found.end(), slots + 1
    if not slots:
        return None
    out.append(re.escape(literal[at:]))
    return re.compile(''.join(out), re.S)


def proof_holds(body, case):
    """Whether a proof file's text `body` holds the case labelled `case`: the label as written, or one rendered from a
    string literal in the file whose slots (`%d`, `%s`, `{}`) take the label's text there, the whole label matching."""
    if case in body:
        return True
    for found in _STRING_LITERAL.finditer(body):
        literal = next(group for group in found.groups() if group is not None)
        pattern = _template(re.sub(r'\\(.)', r'\1', literal))
        if pattern is not None and pattern.fullmatch(case):
            return True
    return False


def manifest_report(repo, rev):
    """The reach manifest of commit `rev` in `repo` (design §6 step 2) checked against the tree the commit holds:
    `{'rev', 'block', 'rows', 'defects': [{'row', 'defect', 'detail'}]}`. A defect is one of `row-unparseable`,
    `delivery-unknown`, `deleted-without-copy`, `destination-missing`, `key-undeclared`, `proof-missing`,
    `proof-file-missing` and `proof-case-missing`. A row holding the destination of a `deleted` row or the proof of a
    `body`, `rail` or `tool` row is checked only when it names one. Whether each removed line has a row is the harness
    lens's judgment (design §6 step 4), not checked here."""
    import _reach
    message = _git_text(repo, 'show', '-s', '--format=%B', rev)
    if message is None:
        raise ValueError('no commit %s in %s' % (rev, repo))
    found = REACH_BLOCK.search(message)
    report = {'rev': rev, 'block': found is not None, 'rows': 0, 'defects': []}
    if not found:
        return report
    blobs = {}

    def blob(path):
        if path not in blobs:
            blobs[path] = _git_text(repo, 'show', '%s:%s' % (rev, path))
        return blobs[path]

    def defect(number, kind, detail=''):
        report['defects'].append({'row': number, 'defect': kind, 'detail': detail})

    for number, line in enumerate((l for l in found.group(1).splitlines() if l.strip()), 1):
        report['rows'] += 1
        row = parse(line)
        if row is None:
            defect(number, 'row-unparseable', line[:120])
            continue
        delivery, target = str(row.get('delivery') or ''), str(row.get('to') or '')
        proof, copy = str(row.get('proof') or ''), str(row.get('copy') or '').strip()
        kind, _, value = delivery.partition(':')
        if kind == 'deleted' and value:
            if not copy:
                defect(number, 'deleted-without-copy', delivery)
        elif delivery in DELIVERIES or (kind in PROOF_REQUIRED_KINDS and value):
            destination = re.split(r' §|::', target, maxsplit=1)[0].strip()
            text = blob(destination) if destination and destination != '-' else None
            if text is None:
                defect(number, 'destination-missing', target)
            elif kind in PROOF_REQUIRED_KINDS:
                declared = _reach.parse_declaration(text)
                if not declared or (kind, value) not in declared[1]:
                    defect(number, 'key-undeclared', '%s on %s' % (delivery, destination))
        else:
            defect(number, 'delivery-unknown', delivery)
            continue
        if kind in PROOF_REQUIRED_KINDS and value and not proof:
            defect(number, 'proof-missing', delivery)
        elif proof:
            proof_path, _, case = proof.partition('::')
            body = blob(proof_path.strip())
            if body is None:
                defect(number, 'proof-file-missing', proof_path)
            elif case.strip() and not proof_holds(body, case.strip()):
                defect(number, 'proof-case-missing', proof)
    return report


def sessions_from(path):
    """Transcript paths listed one per line; an MSYS `/c/...` spelling becomes `C:/...` where Python needs it."""
    listed = []
    with open(path, encoding='utf-8') as handle:
        for line in handle:
            line = line.strip()
            match = re.match(r'^/([A-Za-z])/(.*)$', line) if os.name == 'nt' else None
            if line:
                listed.append('%s:/%s' % (match.group(1).upper(), match.group(2)) if match else line)
    return listed


def transcripts(args, since=None):
    """(paths, coverage, roots) for the `report` subcommand."""
    if args.sessions:
        coverage = new_coverage()
        paths = []
        for path in sessions_from(args.sessions):
            if os.path.isfile(path):
                paths.append(path)
            else:
                coverage['gaps'].append(path)
        return paths, coverage, []
    roots = args.roots or guard_denials.default_roots()
    project = args.project or (None if args.roots else default_project())
    paths, coverage = select(roots, project, since)
    return paths, coverage, roots


def render(report, as_json):
    if as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return
    for key, value in report.items():
        print('%s: %s' % (key, json.dumps(value) if isinstance(value, (dict, list)) else value))


def day(text):
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError('expected YYYY-MM-DD, got %r' % text)


def log_path(args):
    import _hook_state
    import _reach
    return args.log or os.path.join(_hook_state.state_dir(), _reach.LOG_NAME)


def declared_units(root):
    """{`kind:value`: [unit paths]} for every key a reference under `root` declares."""
    import _reach
    units = {}
    for decl in _reach.declared(root):
        for kind, value in decl.keys:
            units.setdefault(key_name((kind, value)), []).append(decl.path)
    return units


RETIRED = ('windows', 'denies', 'edit-reads', 'precursors')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=('misses', 'report', 'manifest'))
    parser.add_argument('--roots', nargs='+', default=None, help="transcript roots (default: the logins' projects)")
    parser.add_argument('--project', default=None, help='project folder slug (default: this project when no --roots)')
    parser.add_argument('--sessions', default=None, help='file listing transcript paths (report)')
    parser.add_argument('--since', type=day, default=None, help='first UTC day (report)')
    parser.add_argument('--log', default=None, help="observer log (misses, report; default: the hooks' state dir)")
    parser.add_argument('--repo', default=None, help='repository holding the commit (manifest; default: this checkout)')
    parser.add_argument('--commit', default=None, help='commit whose reach block is checked (manifest)')
    parser.add_argument('--json', action='store_true')
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv and argv[0] in RETIRED:
        print('error: `%s` is retired; the commands that remain are misses, report and manifest' % argv[0],
              file=sys.stderr)
        return 2
    args = parser.parse_args(argv)
    code = 0
    if args.command == 'manifest':
        if not args.commit:
            parser.error('manifest needs --commit')
        repo = args.repo or os.path.dirname(os.path.dirname(HERE))
        try:
            report = manifest_report(repo, args.commit)
        except ValueError as error:
            print(str(error), file=sys.stderr)
            return 2
        code = 1 if report['defects'] else 0
    elif args.command == 'misses':
        rows = read_log(log_path(args))
        report = {'log': log_path(args), 'rows': len(rows), 'keys': miss_report(rows)}
    else:
        rows = read_log(log_path(args))
        paths, coverage, _ = transcripts(args, args.since)
        root = os.path.dirname(os.path.dirname(HERE))
        report = reach_report(rows, paths, coverage, declared_units(root))
        report.update({'log': log_path(args), 'rows': len(rows), 'coverage': coverage})
    render(report, args.json)
    return code


if __name__ == '__main__':
    sys.exit(main())
