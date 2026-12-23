#!/usr/bin/env python3
"""The shape of `gate_cadence`, a job's cadence table in the adaptation files, and its one validator.

`tools/adaptation.py` owns the layering: `reach` and `reach_exempt` union across layers, so the harness layer's
`.claude/**` entry reaches every consumer. Keys:
  - `slice`, `merge`, `close`: command forms a rails' `Your checks` line prints verbatim (`tools/guard_text.py`).
  - `reach` ({name, paths: [glob], cmd, optional readers: [glob] naming the tracked files that may read another by its
    path}), `reach_exempt` (globs) and `reach_fallback` (the full form): the table `tools/reach_run.py` runs a slice from.
  - `main` ({command: argv list, retry_exits: [int], outputs: [path]}): the gate `scripts/main_check.py` runs on the
    default branch after a land (absent: the project runs none). Exit 0 passes, exit 1 fails and names each failed
    test as a `FAILED_TEST=<id>` stdout line (and may list each test it saw pass as a `PASSED_TEST=<id>` line, which
    clears that open row on exit 0 or 1; a gate that runs only some tests lists them, since a green gate that lists
    none clears every open gate row), an exit in `retry_exits` is rerun once, any other exit is no verdict,
    and `outputs` are paths the gate writes, which owe no gate when a range changes only them and harness paths.

`errors(value)` returns the shape errors of a merged table, [] when it is valid; an unknown key is one. `load()`
stays lenient, so this is the per-value check for this key: `adaptation.py get gate_cadence` exits 1 on an error,
`scripts/main_check.py` refuses a table it rejects. A new key is a `KEYS` entry plus its check and a case in
`tests/test_gate_cadence.py`.
"""
KEYS = ("slice", "merge", "close", "reach", "reach_exempt", "reach_fallback", "main")


def _command_forms(value, key: str) -> list:
    rows = value.get(key, [])
    if not isinstance(rows, list):
        return ["%s is not a list" % key]
    return ["%s[%d] is not a non-empty string" % (key, index)
            for index, row in enumerate(rows) if not isinstance(row, str) or not row.strip()]


def _reach_errors(value) -> list:
    errors = []
    rows = value.get("reach", [])
    if not isinstance(rows, list):
        return ["reach is not a list"]
    for index, row in enumerate(rows):
        where = "reach[%d]" % index
        if not isinstance(row, dict):
            errors.append("%s is not an object" % where)
            continue
        unknown = sorted(set(row) - {"name", "paths", "readers", "cmd"})
        if unknown:
            errors.append("%s has unknown keys %s" % (where, ", ".join(unknown)))
        for field in ("name", "cmd"):
            if not isinstance(row.get(field), str) or not row[field].strip():
                errors.append("%s.%s is not a non-empty string" % (where, field))
        paths = row.get("paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(g, str) and g.strip() for g in paths):
            errors.append("%s.paths is not a non-empty list of globs" % where)
        readers = row.get("readers")
        if "readers" in row and (not isinstance(readers, list) or not readers
                                 or not all(isinstance(g, str) and g.strip() for g in readers)):
            errors.append("%s.readers is not a non-empty list of globs" % where)
    exempt = value.get("reach_exempt", [])
    if not isinstance(exempt, list) or not all(isinstance(g, str) and g.strip() for g in exempt):
        errors.append("reach_exempt is not a list of globs")
    fallback = value.get("reach_fallback", "")
    if not isinstance(fallback, str):
        errors.append("reach_fallback is not a string")
    return errors


def _main_errors(value) -> list:
    if "main" not in value:
        return []
    main = value["main"]
    if not isinstance(main, dict):
        return ["main is not an object"]
    errors = []
    unknown = sorted(set(main) - {"command", "retry_exits", "outputs"})
    if unknown:
        errors.append("main has unknown keys %s" % ", ".join(unknown))
    command = main.get("command")
    if not isinstance(command, list) or not command or not all(isinstance(a, str) and a.strip() for a in command):
        errors.append("main.command is not a non-empty argv list of strings")
    exits = main.get("retry_exits", [])
    if not isinstance(exits, list) or not all(isinstance(e, int) and not isinstance(e, bool) for e in exits):
        errors.append("main.retry_exits is not a list of integers")
    outputs = main.get("outputs", [])
    if not isinstance(outputs, list) or not all(isinstance(o, str) and o.strip() for o in outputs):
        errors.append("main.outputs is not a list of paths")
    return errors


def errors(value) -> list:
    """Shape errors of a merged `gate_cadence` value; [] when it is valid."""
    if not isinstance(value, dict):
        return ["is not an object"]
    found = []
    unknown = sorted(set(value) - set(KEYS))
    if unknown:
        found.append("has unknown keys %s" % ", ".join(unknown))
    for key in ("slice", "merge", "close"):
        found += _command_forms(value, key)
    return found + _reach_errors(value) + _main_errors(value)
