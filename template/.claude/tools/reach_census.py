#!/usr/bin/env python3
"""Census of how doctrine and reference text reaches a context window, read from session transcripts.

Usage: python3 .claude/tools/reach_census.py <windows|denies|edit-reads|precursors|misses|report|manifest>
           [--roots DIR ...] [--project ROOT] [--sessions FILE] [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--json]
           [--log FILE] [--repo DIR] [--commit REV]

  windows     context windows per transcript (the first, plus one per compaction), orchestration loads and
              Reads of its references.
  denies      per doctrine deny class (dispatch doctrine, harness edit, classifier no-verdict): denies, sessions,
              identical re-issues within 30 tool uses, tool and main/subagent split, denies per day, and the sessions
              whose transcript is no longer on disk (a session folder with no transcript, or a prompt row in the
              login's `history.jsonl`). A deny is a tool result that matches the class text and is an error or opens
              with `DENIED` (a quoted mention in a non-error result is `matched` only). The rules are those of
              `plans/f1-doctrine-delivery.md` §Method and limits.
  edit-reads  per window with an Edit or Write of a harness doc: whether `principles.md`, a class reference or the
              edit gate's embed (a result saying the reference is included in full) came before the first such edit.
  precursors  per window (main-thread rows): the first launch and whether an artifact write or a gated-skill load
              came before it (`artifact_before`: a Write, Edit or Bash write the artifact seam gives a field, so an
              `artifact:` key can inject; `artifact_file_before`: also a jobs file that declares none;
              `launch_artifact_unwritten`: no such write, and the launch names a file that carries a field now, the
              class only a launch-time delivery reaches); the first harness-doc edit and whether a harness doc of its
              class directory, or any, was Read before it. A Bash write is judged on the heredoc text of the command
              that wrote it, else on the file as it stands now. Each fact is decided by the predicate the hooks use (`reach_observer.family_of`,
              `_reach_artifact`, `harness_edit_skill_reminder`), so the census and the hooks share one definition.
  misses      from the observer log (`--log`, default the hooks' state dir) per key: committing calls, those with
              every declared unit in context (delivered before effect), misses, and the windows facing the key. A unit
              counts under the keys it declares (a launch row holds companion and `artifact:` keys).
  report      `misses` joined to transcripts: adds late deliveries (an artifact written between a unit's injection
              and the launch, design U1) and over-match (windows with an injection and no committing call).
  manifest    `--commit REV`: the commit's fenced `reach` block checked against the tree it holds; exit 1 on a defect.

Transcripts come from `guard_denials.default_roots` (or `--roots`) walked by `guard_denials.transcript_paths`,
kept to this project and its worktrees (`--project` names another). `--sessions` reads transcript paths from a file
instead. A compaction is a boundary `_compaction_record` counts, the definition the hooks use. Coverage (missing
roots, unreadable and unparseable transcripts) prints beside every series.
A transcript that fails to read part way contributes nothing to any count and shows once under `unreadable`.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import statistics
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

REISSUE_USES = 30  # f1: an identical call within the next 30 tool uses
# (class, text a deny result holds); a result takes the first class whose text it holds.
CLASSES = (('dispatch-doctrine', 'the dispatch doctrine is not in context'),
           ('harness-edit', 'Harness edit to'),
           ('classifier-no-verdict', 'gave no verdict'))
# A harness doc: .claude/{skills,commands,reference,rules,guards,agents}/**.md or CLAUDE*.md
HARNESS_DOC = re.compile(r'[/]\.claude[/]((skills|commands|reference|rules|guards|agents)[/].*\.md|CLAUDE[^/]*\.md)$')
EMBED_TEXTS = ('Harness edit to', 'included in full below')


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


def _of_project(name, project):
    return not project or name == project or name.startswith(project + '--')


def _history_day(stamp):
    try:
        return datetime.datetime.fromtimestamp(int(stamp) / 1000, datetime.timezone.utc).strftime('%Y-%m-%d')
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def missing_transcripts(roots, project, since, until, on_disk, coverage=None):
    """Sessions known to have existed in the window whose transcript is no longer on disk, one row each
    (`session`, `source`, `day`), from two stores the client keeps beside the transcripts: a session folder holding
    `subagents` or `tool-results` whose `<session>.jsonl` is gone, and a prompt row in the login's `history.jsonl`
    (its `project` kept to `project`) dated in the window. `on_disk` holds the session ids that have a transcript. A folder or `history.jsonl` that cannot be read is named in
    `coverage['gaps']`."""
    floor = utc_day_start(since)
    found = {}

    def unreadable(path):
        if coverage is not None:
            coverage['gaps'].append('%s (unreadable)' % os.path.abspath(path))

    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            projects = sorted(os.listdir(root))
        except OSError:
            unreadable(root)
            continue
        for proj in projects:
            folder = os.path.join(root, proj)
            if not _of_project(proj, project) or not os.path.isdir(folder):
                continue
            try:
                names = sorted(os.listdir(folder))
            except OSError:
                unreadable(folder)
                continue
            for name in names:
                path = os.path.join(folder, name)
                holds = any(os.path.isdir(os.path.join(path, part)) for part in ('subagents', 'tool-results'))
                try:
                    stamp = os.stat(path).st_mtime
                except OSError:
                    continue
                if holds and name not in on_disk and stamp >= floor:
                    found.setdefault(name, {'session': name, 'source': 'folder', 'day': None})
    for login in sorted({os.path.dirname(os.path.abspath(root)) for root in roots}):
        history = os.path.join(login, 'history.jsonl')
        if not os.path.exists(history):
            continue  # a login with no prompt log: nothing to read
        rows = {}
        try:
            for line in lines_of(history):
                row = parse(line)
                day = _history_day(row.get('timestamp')) if row else None
                session = row.get('sessionId') if row else None
                if (day and session and since <= day <= until and session not in on_disk
                        and _of_project(project_slug(str(row.get('project') or '')), project)):
                    rows.setdefault(session, {'session': session, 'source': 'history', 'day': day})
        except OSError:
            unreadable(history)
            continue
        for session, item in rows.items():
            found.setdefault(session, item)
    return sorted(found.values(), key=lambda item: item['session'])


def is_subagent(path, row):
    return bool(row.get('isSidechain')) or '/subagents/' in path.replace('\\', '/')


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


def first_line_parses(path):
    """False when the first non-blank line is no JSON object: a bound on `unparseable`, not a full parse."""
    for line in lines_of(path):
        if line.strip():
            return parse(line) is not None
    return False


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


def events(path):
    """('boundary', None) at each compaction, ('row', row) for each line that holds a tool use or result."""
    for _, kind, payload in indexed_events(path):
        if kind != 'inject':
            yield kind, payload


def parts(row):
    content = (row.get('message') or {}).get('content')
    return [part for part in content if isinstance(part, dict)] if isinstance(content, list) else []


def norm(path):
    return str(path or '').replace('\\', '/')


def file_windows(path):
    """One transcript's window counts, returned only once the file has been read whole."""
    out = {'windows': 1, 'skill_loads': 0, 'skill_calls': 0, 'reference_reads': {}}
    for kind, row in events(path):
        if kind == 'boundary':
            out['windows'] += 1
            continue
        for part in parts(row):
            if part.get('type') != 'tool_use':
                continue
            args = part.get('input') or {}
            if part.get('name') == 'Skill' and str(args.get('skill', '')).split(':')[-1] == 'orchestration':
                out['skill_calls'] += 1
            elif part.get('name') == 'Read':
                target = norm(args.get('file_path'))
                if target.endswith('/skills/orchestration/SKILL.md') and not (args.get('offset') or args.get('limit')):
                    out['skill_loads'] += 1
                elif '/skills/orchestration/reference/' in target:
                    name = target.rsplit('/', 1)[-1]
                    out['reference_reads'][name] = out['reference_reads'].get(name, 0) + 1
    return out


def window_report(paths, coverage=None):
    out = {'sessions': 0, 'windows': 0, 'skill_loads': 0, 'skill_calls': 0, 'reference_reads': {}}
    for path in paths:
        try:
            one = file_windows(path)
            parses = first_line_parses(path)
        except OSError:  # a file that fails part way adds nothing
            if coverage is not None:
                coverage['unreadable'] += 1
            continue
        out['sessions'] += 1
        for key in ('windows', 'skill_loads', 'skill_calls'):
            out[key] += one[key]
        for name, count in one['reference_reads'].items():
            out['reference_reads'][name] = out['reference_reads'].get(name, 0) + count
        if coverage is not None:
            coverage['files'] += 1
            coverage['read'] += 1
            coverage['unparseable'] += 0 if parses else 1
    return out


def fingerprint(name, args):
    """f1's identity of a call: tool name plus the command (Bash), path and old/new strings (Edit), path and
    content (Write), or the sorted JSON of the input (any other)."""
    args = args if isinstance(args, dict) else {}
    if name == 'Bash':
        body = args.get('command')
    elif name == 'Edit':
        body = [args.get('file_path'), args.get('old_string'), args.get('new_string')]
    elif name == 'Write':
        body = [args.get('file_path'), args.get('content')]
    else:
        body = args
    return '%s\0%s' % (name, json.dumps(body, sort_keys=True, default=str))


def holds_needle(path, needles, chunk=1 << 20):
    """True when the file holds any of `needles` (bytes), read once in chunks and stopped at the first hit. Each chunk
    keeps the last `longest - 1` bytes of the one before, so a needle across a chunk edge is found."""
    keep = max(len(needle) for needle in needles) - 1
    tail = b''
    with open(path, 'rb') as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                return False
            window = tail + block
            if any(needle in window for needle in needles):
                return True
            tail = window[-keep:] if keep else b''


def _digest(print_key):
    return hashlib.sha1(print_key.encode('utf-8', errors='replace')).digest()


def deny_class(text):
    for name, needle in CLASSES:
        if needle in text:
            return name
    return None


def file_denies(path, since, until):
    """Matched results and denies of one transcript, each with its class, day, session, tool and the tool-use
    distance to its first identical re-issue (None when none came within REISSUE_USES)."""
    uses, order, results, count = {}, {}, [], 0  # keyed by `_digest` of a fingerprint: a Write's body is not kept
    stem = os.path.splitext(os.path.basename(path))[0]
    for line in lines_of(path):
        if '"tool_use"' not in line and '"tool_result"' not in line:
            continue
        row = parse(line)
        if row is None:
            continue
        for part in parts(row):
            if part.get('type') == 'tool_use':
                count += 1
                print_key = _digest(fingerprint(part.get('name'), part.get('input')))
                if part.get('id'):
                    uses[part['id']] = (part.get('name') or '?', print_key)
                order.setdefault(print_key, []).append(count)
            elif part.get('type') == 'tool_result':
                text = guard_denials.flatten(part.get('content'))
                name = deny_class(text)
                if not name:
                    continue
                day = guard_denials.utc_day(row.get('timestamp'))
                if day == 'unknown' or not (since <= day <= until):
                    continue
                tool, key = uses.get(part.get('tool_use_id'), ('?', None))
                results.append({'class': name, 'day': day, 'session': row.get('sessionId') or stem, 'tool': tool,
                                'sub': is_subagent(path, row), 'at': count, 'fp': key,
                                'deny': part.get('is_error') is True or text.lstrip().startswith('DENIED')})
    for item in results:
        later = [n for n in order.get(item['fp'], ()) if item['at'] < n <= item['at'] + REISSUE_USES] if item['fp'] else []
        item['gap'] = later[0] - item['at'] if later else None
    return results


def deny_report(paths, since, until, coverage=None):
    table = {name: {'matched': 0, 'denies': 0, 'sessions': set(), 'identical': 0, 'gaps': [], 'by_tool': {},
                    'main': 0, 'subagent': 0} for name, _ in CLASSES}
    needles = [needle.encode() for _, needle in CLASSES]
    days = {}
    for path in paths:
        try:
            found = file_denies(path, since, until) if holds_needle(path, needles) else []
            parses = first_line_parses(path)
        except OSError:
            if coverage is not None:
                coverage['unreadable'] += 1
            continue
        if coverage is not None:
            coverage['files'] += 1
            coverage['read'] += 1
            coverage['unparseable'] += 0 if parses else 1
        for item in found:
            entry = table[item['class']]
            entry['matched'] += 1
            if not item['deny']:
                continue
            entry['denies'] += 1
            days[item['day']] = days.get(item['day'], 0) + 1
            entry['sessions'].add(item['session'])
            entry['by_tool'][item['tool']] = entry['by_tool'].get(item['tool'], 0) + 1
            entry['subagent' if item['sub'] else 'main'] += 1
            if item['gap'] is not None:
                entry['identical'] += 1
                entry['gaps'].append(item['gap'])
    classes = {}
    for name, entry in table.items():
        gaps = entry.pop('gaps')
        entry['sessions'] = len(entry['sessions'])
        entry['median_uses'] = statistics.median(gaps) if gaps else None
        classes[name] = entry
    return {'since': since, 'until': until, 'classes': classes, 'denies_by_day': dict(sorted(days.items()))}


def run_denies(roots, since, until, project=None):
    coverage = new_coverage()
    every = guard_denials.transcript_paths(roots, coverage)
    paths, _ = select(roots, project, since, every, coverage)
    report = deny_report(paths, since, until, coverage)
    report['sessions_denominator'] = sum(1 for path in paths if '/subagents/' not in path.replace('\\', '/'))
    on_disk = {os.path.splitext(os.path.basename(path))[0] for path in every}
    report['missing'] = missing_transcripts(roots, project, since, until, on_disk, coverage)
    report['coverage'] = coverage
    return report


def file_edit_reads(path):
    """One transcript's edit-read counts, returned only once the file has been read whole."""
    out = {'windows': 1, 'faced': 0, 'principles_first': 0, 'class_first': 0, 'embed_first': 0}
    loaded, seen = set(), False
    for kind, row in events(path):
        if kind == 'boundary':
            out['windows'] += 1
            loaded, seen = set(), False
            continue
        for part in parts(row):
            if part.get('type') == 'tool_result':
                text = json.dumps(part.get('content'))
                if all(needle in text for needle in EMBED_TEXTS):
                    loaded.add('embed')
            elif part.get('type') == 'tool_use':
                name, args = part.get('name'), part.get('input') or {}
                target = norm(args.get('file_path'))
                if name == 'Read':
                    if target.endswith('instruction_quality/reference/principles.md'):
                        loaded.add('principles')
                    elif '/instruction_quality/reference/' in target:
                        loaded.add('class')
                elif name in ('Edit', 'Write') and HARNESS_DOC.search(target) and not seen:
                    seen = True
                    out['faced'] += 1
                    out['principles_first'] += 'principles' in loaded
                    out['class_first'] += 'class' in loaded
                    out['embed_first'] += 'embed' in loaded
    return out


def edit_read_report(paths, coverage=None):
    out = {'sessions': 0, 'windows': 0, 'faced': 0, 'principles_first': 0, 'class_first': 0, 'embed_first': 0}
    for path in paths:
        try:
            one = file_edit_reads(path)
            parses = first_line_parses(path)
        except OSError:  # a file that fails part way adds nothing
            if coverage is not None:
                coverage['unreadable'] += 1
            continue
        out['sessions'] += 1
        for key, value in one.items():
            out[key] += value
        if coverage is not None:
            coverage['files'] += 1
            coverage['read'] += 1
            coverage['unparseable'] += 0 if parses else 1
    return out


# ---- precursors, misses, report, manifest (S2b) -----------------------------------------------------------------------
# The hooks' own predicates decide every fact here: `reach_observer.family_of` says what a committing call is,
# `_reach_artifact` what an artifact write is, `harness_edit_skill_reminder` what a harness doc is, `_reach` what a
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


def committing_family(name, args, cwd):
    """The key family of a tool call (`reach_observer.family_of`), None when none covers it or the call cannot be parsed."""
    import reach_observer
    try:
        return reach_observer.family_of({'tool_name': name, 'tool_input': args, 'cwd': cwd or '.'})
    except Exception:  # noqa: BLE001 - a call the shell parser cannot read is no committing call
        return None


def launch_carries_fields(name, args, cwd):
    """Whether a launch call names an artifact (`_reach_artifact.launch_artifacts`) that carries a field, judged on the
    file as it stands now: the files only a launch-time delivery reaches when no write of the window made them."""
    import _reach_artifact
    try:
        pairs = _reach_artifact.launch_artifacts({'tool_name': name, 'tool_input': args, 'cwd': cwd or '.'})
        return any(_reach_artifact.fields(path, text) for path, text in pairs)
    except Exception:  # noqa: BLE001 - a call the readers cannot parse names no artifact
        return False


def _doctrine_load(name, args):
    """Whether a call loads a gated skill a launch needs: a Skill call or a whole Read of its `SKILL.md`."""
    import _reach
    skills = {skill for family in _reach.FAMILY_COMPANIONS.values() for skill in family}
    if name == 'Skill':
        return str(args.get('skill', '')).split(':')[-1] in skills
    target = norm(args.get('file_path'))
    return (name == 'Read' and not (args.get('offset') or args.get('limit'))
            and any(target.endswith('/skills/%s/SKILL.md' % skill) for skill in skills))


PRECURSOR_KEYS = ('windows', 'launch_windows', 'artifact_before', 'artifact_file_before', 'no_artifact_before',
                  'launch_artifact_unwritten', 'doctrine_before',
                  'neither_before', 'edit_windows', 'same_class_read_before', 'any_harness_read_before')


def file_precursors(path):
    """One transcript's precursor counts (design F14), returned only once the file has been read whole. Per context
    window, over main-thread rows: the first launch and whether an artifact write or a gated-skill load came earlier in
    the window; the first harness-doc edit and whether a harness doc of its class directory, or any, was Read earlier."""
    import harness_edit_skill_reminder as harness
    out = dict.fromkeys(PRECURSOR_KEYS, 0)
    known = {}

    def fresh():
        return {'artifact': False, 'artifact_file': False, 'doctrine': False, 'reads': set(), 'launched': False, 'edited': False,
                'counted': False}

    seen = fresh()
    for kind, row in events(path):
        if kind == 'boundary':
            seen = fresh()
            continue
        if row.get('isSidechain'):
            continue
        if not seen['counted']:  # a window counts once a main-thread row is in it: only such rows hold launches and edits
            seen['counted'] = True
            out['windows'] += 1
        for part in parts(row):
            if part.get('type') != 'tool_use':
                continue
            name, args = part.get('name') or '', part.get('input') or {}
            family = committing_family(name, args, row.get('cwd'))
            if family == 'launch' and not seen['launched']:
                seen['launched'] = True
                out['launch_windows'] += 1
                out['artifact_before' if seen['artifact'] else 'no_artifact_before'] += 1
                out['artifact_file_before'] += seen['artifact'] or seen['artifact_file']
                out['doctrine_before'] += seen['doctrine']
                out['neither_before'] += not (seen['artifact'] or seen['doctrine'])
                out['launch_artifact_unwritten'] += (not seen['artifact']
                                                     and launch_carries_fields(name, args, row.get('cwd')))
            if family == 'harness-edit' and not seen['edited']:
                seen['edited'] = True
                out['edit_windows'] += 1
                tail = harness.harness_tail(str(args.get('file_path') or ''))
                out['same_class_read_before'] += tail.split('/')[0].lower() in seen['reads']
                out['any_harness_read_before'] += bool(seen['reads'])
            wrote = artifact_write(name, args, known, row.get('cwd'))
            seen['artifact'] = seen['artifact'] or wrote == 'fields'
            seen['artifact_file'] = seen['artifact_file'] or bool(wrote)
            if _doctrine_load(name, args):
                seen['doctrine'] = True
            if name == 'Read' and harness.is_harness_file(str(args.get('file_path') or '')):
                seen['reads'].add(harness.harness_tail(str(args.get('file_path'))).split('/')[0].lower())
    return out


def precursor_report(paths, coverage=None):
    out = dict.fromkeys(PRECURSOR_KEYS, 0)
    out['sessions'] = 0
    for path in paths:
        try:
            one = file_precursors(path)
            parses = first_line_parses(path)
        except OSError:  # a file that fails part way adds nothing
            if coverage is not None:
                coverage['unreadable'] += 1
            continue
        out['sessions'] += 1
        for key in PRECURSOR_KEYS:
            out[key] += one[key]
        if coverage is not None:
            coverage['files'] += 1
            coverage['read'] += 1
            coverage['unparseable'] += 0 if parses else 1
    return out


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
    """(paths, coverage, roots) for the windows and edit-reads subcommands."""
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
        if key == 'classes':
            for name, entry in value.items():
                print('%-22s %s' % (name, ' '.join('%s=%s' % pair for pair in entry.items())))
        elif key == 'missing':
            print('missing transcripts: %d' % len(value))
            for item in value:
                print('  %(session)s %(source)s %(day)s' % item)
        else:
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('command', choices=('windows', 'denies', 'edit-reads', 'precursors', 'misses', 'report',
                                            'manifest'))
    parser.add_argument('--roots', nargs='+', default=None, help="transcript roots (default: the logins' projects)")
    parser.add_argument('--project', default=None, help='project folder slug (default: this project when no --roots)')
    parser.add_argument('--sessions', default=None,
                        help='file listing transcript paths (windows, edit-reads, precursors)')
    parser.add_argument('--since', type=day, default=None, help='first UTC day (denies: required)')
    parser.add_argument('--until', type=day, default=None, help='last UTC day (denies: default today)')
    parser.add_argument('--log', default=None, help="observer log (misses, report; default: the hooks' state dir)")
    parser.add_argument('--repo', default=None, help='repository holding the commit (manifest; default: this checkout)')
    parser.add_argument('--commit', default=None, help='commit whose reach block is checked (manifest)')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    code = 0
    if args.command == 'denies':
        if not args.since:
            parser.error('denies needs --since')
        until = args.until or datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
        roots = args.roots or guard_denials.default_roots()
        project = args.project or (None if args.roots else default_project())
        report = run_denies(roots, args.since, until, project)
    elif args.command == 'manifest':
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
    elif args.command == 'report':
        rows = read_log(log_path(args))
        paths, coverage, _ = transcripts(args, args.since)
        root = os.path.dirname(os.path.dirname(HERE))
        report = reach_report(rows, paths, coverage, declared_units(root))
        report.update({'log': log_path(args), 'rows': len(rows), 'coverage': coverage})
    else:
        paths, coverage, _ = transcripts(args, args.since)
        report = {'windows': window_report, 'edit-reads': edit_read_report,
                  'precursors': precursor_report}[args.command](paths, coverage)
        report['coverage'] = coverage
    render(report, args.json)
    return code


if __name__ == '__main__':
    sys.exit(main())
