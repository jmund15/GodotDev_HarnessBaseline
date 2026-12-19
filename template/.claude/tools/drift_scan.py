#!/usr/bin/env python3
"""Lists the files that still name a string literal a change removed.

The literals a diff removes from files matching `drift_scan.sources`, minus those the same file's added lines
still hold, are searched for in every file matching `drift_scan.consumers`, where a line hits only when the literal is a
whole quoted string there or the whole body of a regex literal (`/Item/i`, `/^Item$/`); `Items` or `Item list`
in quotes do not hit `Item`. Each removed literal with a hit prints one row (below); the run exits 1 when any hit exists.

A literal is a pattern, not only fixed text: a template renders each hole from the file's own bindings (a parameter
default, a constant, a JSX prop or alias; a hole with no binding is a wildcard). A removed pattern is kept, not
drifted, when the same file's added lines still render an equal pattern — `New ${noun}` with `noun = "entry"` is
`New entry` on both sides — so turning a literal into a template changes nothing a consumer sees. A concrete
consumer string matches a concrete pattern when equal and a wildcard pattern when its text fits the fixed parts; a
template consumer matches only the same pattern shape. A consumer comment quoting a removed literal renders nothing
and does not hit.

A pattern whose rendered set the scan cannot list is `wide`: a set past `MAX_VARIANTS` or deeper than `MAX_DEPTH`, a hole
the file never binds, a string chain the scan does not read, or a fallback or ternary with an unreadable side. A wide
pattern never holds a removed literal in exact mode (the holder or the removed pattern), and it keeps any other source it
might render the literal from being the one holder, so a literal whose only other holders are wide stays a hit. In
substring mode its fixed parts still hold; only the equal-shape shortcut is off.

A literal that left one source file but is still rendered by another is moved, not removed, and does not hit. It
counts as moved when another source file's added lines in the same diff hold it, or when at most one other source file
in the working tree holds it. A literal the same file still holds on another line was never removed. Test files
(`*.test.*`, `*.spec.*`) render nothing, so they never count as holders and a literal leaving one is no removal. A moved literal that consumer lines name prints as `held: "<literal>"
left <source file>; <holder> still holds it; <n> consumer line(s) not listed` and does not change the exit code.

A literal two or more other source files render (a common word) hits like any other: whether a spec still targets the
screen that lost the word is not in what the scan reads, so no count of holders or consumer files rules on it. One
`drift:` row per removed literal lists every consumer line that names it, grouped by file, and says how many other
source files render it and which, so each literal is ruled on in one read:
`drift: "<literal>" left <source file>; <n> other source file(s) render it (<a>, <b>, +<k> more); still in <file>:<l1>,<l2> <file>:<l3>`.

What holds a literal depends on how the consumer line matches it. A Playwright locator that takes text (`getByText`,
`getByLabel`, `getByPlaceholder`, `getByTitle`, `getByAltText`, `getByRole`'s `name`, `hasText`, `toContainText`) matches
by substring unless the call sets `exact: true`, and the `getBy*` forms and `hasText` ignore case and whitespace; a
regex with no anchor is a substring match too. A source string that contains the literal as words of its own
(`Look` is in `Look and feel`, not in `Looking`, `data-look` or `Avatar.look`), then holds it, where an exact use (a
whole-text assertion, an anchored regex, a call the scan does not know) needs an equal string. `getByLabel`,
`getByPlaceholder`, `getByTitle` and `getByAltText` read one attribute (`aria-label`, `placeholder`, `title`, `alt`),
so the one other source that holds the literal in that attribute holds it for them, however many hold the word as text.
A spec's link to the sources it exercises is not in what the scan reads: the holders only decide whether a literal
was moved. It runs no test and starts nothing.

Config, key `drift_scan` of the project adaptation file (read through `tools/adaptation.py`):
  sources     list of globs ('**' crosses folders) whose removed literals count
  consumers   list of globs searched for those literals
  min_length  shortest literal kept (default 1)
  ignore      list of regexes; a literal matching one is dropped (re.search)
A literal is text in single quotes, double quotes or backticks, or JSX text. No `drift_scan` key: prints
`drift_scan: not configured` and exits 0.

Text inside a code comment (`/* */`, `//`, JSX `{/* */}`) renders nothing, so a removed line counts only for its code
part. A small lexer (strings, `/* */`, and `//` except in `.css`) blanks the comment text. Which old lines are comment
comes from the old file at the merge base (`--base`, the default), so a removed line inside a block comment whose
markers did not change is seen. With `--diff-file` only the diff is known: the lexer runs over each hunk's old side
(context plus removed lines) from code state, so a removed line sits in a comment only when the hunk shows the opening
marker; a `-U0` diff shows none, so a removed line in the middle of a block comment reads as code there. A regex
literal holding a quote or `//` can fool the lexer.

Input: `git diff <merge-base with main>` (committed plus uncommitted); `--base REF` replaces main,
`--diff-file FILE` replaces git, `--paths P...` keeps only those source files.
"""
import argparse
import os
import re
import sys
from collections import namedtuple
from functools import lru_cache

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "hooks"))
import _git_run  # noqa: E402
import adaptation  # noqa: E402
from _checkout_root import harness_root  # noqa: E402

ACCEPTS = "drift_scan.py [--repo DIR] [--base REF | --diff-file FILE] [--paths PATH ...]"
EXAMPLE = "python3 .claude/tools/drift_scan.py --base main --paths src/Board.tsx"

_QUOTED = re.compile(r"""'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`""")
_REGEX = re.compile(r"/((?:[^/\\\n*]|\\.)(?:[^/\\\n]|\\.)*)/[a-z]*")
_JSX_TEXT = re.compile(r"(?<![=\-])>([^<>{}]+)(?=<|$)")
_TEST_FILE = re.compile(r"\.(?:test|spec)\.[^/]+$")
_ATTR = re.compile(r"""["']?(aria-label|placeholder|title|alt)["']?\s*[=:]\s*\{?\s*(?:'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)"|`((?:[^`\\]|\\.)*)`)""")
_CODE_CHARS = re.compile(r"[<>{}();=\[\]]|^\s*(//|/\*|\*|import |export |const |let |return )")
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        print("drift_scan: %s\naccepts: %s\nexample: %s" % (message, ACCEPTS, EXAMPLE), file=sys.stderr)
        sys.exit(2)


def glob_re(pattern):
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile("^" + out + "$")


def matches(path, globs):
    return any(glob_re(g).match(path) for g in globs)


# A literal is a pattern: a tuple of fixed strings and `None` wildcards (a template hole whose value the file does not
# bind). A plain string is the one-part pattern `(s,)`. A template renders each hole from the file's own bindings (a
# default parameter, a constant, a property or JSX value), so `New ${noun}` with `noun = "entry"` still renders
# `New entry`; a hole with no binding is a wildcard, which a consumer string can match.
Lit = namedtuple("Lit", "raw pat wide", defaults=(False,))

# A pattern whose rendered set the scan cannot list is `wide`: a set past MAX_VARIANTS or an expression deeper than
# MAX_DEPTH (dropped to a wildcard), a hole the file never binds, a string chain the scan does not read, or a
# fallback or ternary with a side it cannot read (its readable side is kept, but the set is only part of what renders).
# A wide pattern fits strings the scan cannot say it renders, so in exact mode (`Holders.of`) it never holds a removed
# literal, as the holder or as the removed pattern, and a literal whose only other holders are wide stays a hit: a false
# `held` hides a test that still names a word that left its screen until a gate run fails, a false hit costs one read.
# In sub mode a wide pattern's certain fixed parts still hold; only the equal-shape shortcut is off. On a removed
# literal a wildcard only adds hits. The numbers bound the work (each variant is compared with every consumer string);
# 256 is the cap raw_pats already used.
MAX_VARIANTS = 256
MAX_DEPTH = 6  # the nesting the parser already allowed; a deeper expression reads as unknown (a wide wildcard)


class _Wide(Exception):
    """An expression the bound or the depth cap dropped: unknown, and marked so."""


OVER = ()  # `file_env` value of a name bound to more values than MAX_VARIANTS
_partial = [False]  # set by eval_expr when a fallback or ternary side was unreadable, so its set is not the whole
Drop = namedtuple("Drop", "raw pats src wide", defaults=(frozenset(),))  # wide: the pats the scan cannot list


def _norm_parts(parts):
    out = []
    for p in parts:
        if p is None:
            if not out or out[-1] is not None:
                out.append(None)
        elif p:
            if out and out[-1] is not None:
                out[-1] += p
            else:
                out.append(p)
    if len(out) == 1 and out[0] is None:
        return ()
    return tuple(out)


def pat_text(pat):
    """The concrete string of a pattern with no wildcard, else None."""
    return pat[0] if len(pat) == 1 and pat[0] is not None else None


def _pat_re(pat):
    return re.compile("(?s)^" + "".join(".*" if p is None else re.escape(p) for p in pat) + "$")


@lru_cache(maxsize=None)
def pat_accepts_cached(pat):
    return _pat_re(pat)


def pat_accepts(pat, s):
    """True when concrete string `s` can be what pattern `pat` renders."""
    if not pat:
        return False
    text = pat_text(pat)
    if text is not None:
        return text == s
    return pat_accepts_cached(pat).match(s) is not None


def translates(new_pat, old_pat):
    """True when `new_pat` is the text `old_pat` names: an equal literal, or an equal template shape with wildcards."""
    if not new_pat or not old_pat:
        return False
    old = pat_text(old_pat)
    if old is not None:
        return pat_text(new_pat) == old
    return new_pat == old_pat


def pats_relate(a, b):
    """True when patterns `a` and `b` can name the same rendered text."""
    ta, tb = pat_text(a), pat_text(b)
    if ta is not None and tb is not None:
        return ta == tb
    if ta is not None:
        return pat_accepts(b, ta)
    if tb is not None:
        return pat_accepts(a, tb)
    return a == b


def _first_group(groups):
    return next((g for g in groups if g is not None), None)


def template_parts(raw):
    """[('lit', text) | ('expr', text)] chunks of a template body, or None when a hole is unbalanced."""
    chunks, buf, i, n = [], [], 0, len(raw)
    while i < n:
        if raw.startswith("${", i):
            if buf:
                chunks.append(("lit", "".join(buf)))
                buf = []
            depth, j = 1, i + 2
            while j < n and depth:
                c = raw[j]
                if c in "'\"`":
                    q, j = c, j + 1
                    while j < n and raw[j] != q:
                        j += 2 if raw[j] == "\\" else 1
                    j += 1
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                j += 1
            if depth:
                return None
            chunks.append(("expr", raw[i + 2:j - 1]))
            i = j
        else:
            buf.append(raw[i])
            i += 1
    if buf:
        chunks.append(("lit", "".join(buf)))
    return chunks


_BIND_EQ = re.compile(
    r"""\b([A-Za-z_$][\w$]*)\s*(?<![=!<>])=(?![=>])\s*(?:"((?:\\.|[^"\\\n])*)"|'((?:\\.|[^'\\\n])*)'|`((?:\\[\s\S]|[^`\\])*)`)""")
_BIND_ALIAS = re.compile(r"""\b([A-Za-z_$][\w$]*)\s*(?<![=!<>])=(?![=>])\s*([A-Za-z_$][\w$]*)(?![\w$.(\[])""")
_DECLARE = re.compile(r"\b(?:const|let|var)\s+(\{[^}]*\}|\[[^\]]*\]|[A-Za-z_$][\w$]*)")


def _declared(text):
    """Names a file declares as variables or parameters (any value, literal or not)."""
    names = set()
    for m in _DECLARE.finditer(text):
        names |= set(_IDENT.findall(m.group(1)))
    for m in re.finditer(r"\bfunction\s*[A-Za-z_$]?[\w$]*\s*\(([^()]*)\)", text):
        names |= set(_IDENT.findall(m.group(1)))
    for m in re.finditer(r"\(([^()]*)\)\s*(?::[^=;]+)?=>", text):
        names |= set(_IDENT.findall(m.group(1)))
    return names


def file_env(lines, path):
    """Literal values bound to names in a file: parameter defaults, declarations and aliases; a JSX prop value (a
    name outside those) counts only when the file declares no variable of that name."""
    text = "\n".join(mask_comments(lines, has_line_comments(path)))
    strong, weak, refs = {}, {}, {}
    for m in _BIND_EQ.finditer(text):
        v = _first_group(m.groups()[1:])
        if v is None:
            continue
        before = text[:m.start()].rstrip()
        if re.search(r"\b(?:const|let|var)$", before) or (before and before[-1] in "{,("):
            strong.setdefault(m.group(1), set()).add(v)
        else:
            weak.setdefault(m.group(1), set()).add(v)
    for m in _BIND_ALIAS.finditer(text):
        refs.setdefault(m.group(1), set()).add(m.group(2))
    declared = _declared(text)
    vals = {k: set(v) for k, v in strong.items()}
    for name, vs in weak.items():
        if name not in vals and name not in declared:
            vals[name] = set(vs)
    changed = True
    while changed:
        changed = False
        for name, others in refs.items():
            if name not in vals and (name in declared or name not in weak):
                continue
            cur = vals.setdefault(name, set())
            for other in others:
                for v in vals.get(other, ()):
                    if v not in cur:
                        cur.add(v)
                        changed = True
    return {k: tuple(sorted(v)) if len(v) <= MAX_VARIANTS else OVER for k, v in vals.items() if v}


def _top_index(expr, want):
    depth, i, n, quote = 0, 0, len(expr), None
    while i < n:
        c = expr[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and expr.startswith(want, i):
            return i
        i += 1
    return -1


def _top_ternary(expr):
    q = _top_index(expr, "?")
    if q <= 0 or (q + 1 < len(expr) and expr[q + 1] in "?."):
        return None
    depth, i, n, quote, nested = 0, q + 1, len(expr), None, 0
    while i < n:
        c = expr[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0:
            if c == "?":
                nested += 1
            elif c == ":":
                if nested == 0:
                    return expr[q + 1:i], expr[i + 1:]
                nested -= 1
        i += 1
    return None


def _concat(lists):
    """Every concatenation of one value per list; raises _Wide when there are more than MAX_VARIANTS."""
    acc = {""}
    for vals in lists:
        acc = {a + b for a in acc for b in vals}
        if len(acc) > MAX_VARIANTS:
            raise _Wide
    return acc


def _string_chain(vals, rest):
    pos = 0
    while pos < len(rest):
        r = rest[pos:]
        m = re.match(r"\s*\.\s*(toLowerCase|toUpperCase|trim|trimStart|trimEnd)\(\)", r)
        if m:
            fn = {"toLowerCase": str.lower, "toUpperCase": str.upper, "trim": str.strip,
                  "trimStart": str.lstrip, "trimEnd": str.rstrip}[m.group(1)]
            vals = tuple(fn(v) for v in vals)
            pos += m.end()
            continue
        m = re.match(r"\s*\[\s*(-?\d+)\s*\]", r)
        if m:
            idx = int(m.group(1))
            vals = tuple(v[idx] if -len(v) <= idx < len(v) else "" for v in vals)
            pos += m.end()
            continue
        m = re.match(r"\s*\.\s*(slice|at)\(([^()]*)\)", r)
        if m and re.fullmatch(r"\s*(?:-?\d+\s*(?:,\s*-?\d+\s*)?)?", m.group(2)):
            args = [int(x) for x in re.findall(r"-?\d+", m.group(2))]
            if m.group(1) == "at":
                if len(args) != 1:
                    return None
                vals = tuple(v[args[0]] if -len(v) <= args[0] < len(v) else "" for v in vals)
            elif len(args) == 0:
                vals = tuple(v for v in vals)
            elif len(args) == 1:
                vals = tuple(v[args[0]:] for v in vals)
            else:
                vals = tuple(v[args[0]:args[1]] for v in vals)
            pos += m.end()
            continue
        return None
    return tuple(sorted(set(vals)))


def _eval_template(raw, env, depth):
    chunks = template_parts(raw)
    if chunks is None:
        return None
    lists = []
    for kind, body in chunks:
        if kind == "lit":
            lists.append((body,))
        else:
            vals = eval_expr(body, env, depth + 1)
            if not vals:
                return None
            lists.append(vals)
    joined = _concat(lists)
    return tuple(sorted(joined)) if joined else None


def eval_expr(expr, env, depth=0):
    """Literal strings an expression can be from the file's bindings; None when unknown; raises _Wide when the bound or
    the depth cap dropped it."""
    if depth > MAX_DEPTH:
        raise _Wide
    e = expr.strip()
    while e.startswith("(") and e.endswith(")"):
        d, ok = 0, True
        for i, c in enumerate(e):
            if c == "(":
                d += 1
            elif c == ")":
                d -= 1
                if d == 0 and i != len(e) - 1:
                    ok = False
                    break
        if not ok:
            break
        e = e[1:-1].strip()
    if not e:
        return None
    for op in ("||", "??"):
        idx = _top_index(e, op)
        if idx > 0:
            out = set()
            for side in (e[:idx], e[idx + 2:]):
                vals = eval_expr(side, env, depth + 1)
                if vals:
                    out |= set(vals)
                else:
                    _partial[0] = True
            return tuple(sorted(out)) if out else None
    ternary = _top_ternary(e)
    if ternary is not None:
        out = set()
        for side in ternary:
            vals = eval_expr(side, env, depth + 1)
            if vals:
                out |= set(vals)
            else:
                _partial[0] = True
        return tuple(sorted(out)) if out else None
    idx = _top_index(e, "+")
    if idx > 0:
        left = eval_expr(e[:idx], env, depth + 1)
        right = eval_expr(e[idx + 1:], env, depth + 1)
        joined = _concat([left, right]) if left and right else None
        return tuple(sorted(joined)) if joined else None
    if e[0] in "'\"`":
        qch, j = e[0], 1
        while j < len(e):
            if e[j] == "\\":
                j += 2
                continue
            if e[j] == qch:
                break
            j += 1
        if j >= len(e):
            return None
        body, rest = e[1:j], e[j + 1:]
        vals = _eval_template(body, env, depth + 1) if qch == "`" else (body,)
        if not vals:
            return None
        return _string_chain(vals, rest) if rest.strip() else vals
    m = re.match(r"[A-Za-z_$][\w$]*", e)
    if not m:
        return None
    vals = env.get(m.group(0))
    if vals is OVER:
        raise _Wide
    if not vals:
        return None
    rest = e[m.end():]
    return _string_chain(vals, rest) if rest.strip() else vals


def raw_pats(raw, env, template):
    """Lit patterns a quoted body names: one concrete string, or each rendering its holes resolve to. A pattern with
    holes and almost no static text is too loose to identify anything and is dropped."""
    raw = raw.strip()
    if not raw:
        return []
    if not template or "${" not in raw:
        return [Lit(raw, (raw,))]
    chunks = template_parts(raw)
    if chunks is None:
        return [Lit(raw, (raw,))]
    choices, total, wide = [], 1, False
    for kind, body in chunks:
        if kind == "lit":
            choices.append([body])
        else:
            _partial[0] = False
            try:
                vals = eval_expr(body, env) if env is not None else None
            except _Wide:
                vals, wide = None, True
            wide = wide or not vals or _partial[0]
            choices.append(list(vals) if vals else [None])
        total *= len(choices[-1])
    if total > MAX_VARIANTS:
        choices, wide = [c if len(c) == 1 else [None] for c in choices], True
    combos = [()]
    for c in choices:
        combos = [a + (b,) for a in combos for b in c]
    out, seen = [], set()
    for combo in combos:
        pat = _norm_parts(combo)
        if pat and pat not in seen:
            static = "".join(p for p in pat if p is not None)
            if pat_text(pat) is not None or sum(1 for c in static if not c.isspace()) >= 2:
                seen.add(pat)
                out.append(Lit(raw, pat, wide))
    return out


def scan_quoted(line):
    """Yield (start, body, template) for each string and template literal on a line, reading a template whole even
    when one of its holes holds another template."""
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c in "'\"":
            j = i + 1
            while j < n and line[j] != c:
                j += 2 if line[j] == "\\" else 1
            if j < n:
                yield i, line[i + 1:j], False
                i = j + 1
                continue
            i += 1
        elif c == "`":
            j, depth = i + 1, 0
            while j < n:
                ch = line[j]
                if ch == "\\":
                    j += 2
                    continue
                if depth == 0 and ch == "`":
                    break
                if depth == 0 and ch == "$" and j + 1 < n and line[j + 1] == "{":
                    depth, j = 1, j + 2
                    continue
                if depth > 0:
                    if ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                    elif ch in "'\"`":
                        q, j = ch, j + 1
                        while j < n and line[j] != q:
                            j += 2 if line[j] == "\\" else 1
                        j += 1
                        continue
                j += 1
            if j < n:
                yield i, line[i + 1:j], True
                i = j + 1
                continue
            i += 1
        else:
            i += 1


def line_lits(line, env):
    """[Lit]: the literals a line names — quoted strings, templates rendered from the file's bindings, and JSX text."""
    out, found = [], False
    for _, body, template in scan_quoted(line):
        found = True
        out.extend(raw_pats(body, env, template=template))
    for m in _JSX_TEXT.finditer(line):
        found = True
        out.extend(raw_pats(m.group(1), env, template=False))
    if not found and line.strip() and not _CODE_CHARS.search(line):
        out.extend(raw_pats(line, env, template=False))
    return out


# How a consumer line matches the text it names: `mode` 'exact' (an equal string) or 'sub' (a string that contains
# it), `fold` (case and whitespace ignored), `attr` (the one attribute the call reads, or None).
Use = namedtuple("Use", "mode fold attr")
EXACT = Use("exact", False, None)

# Locators that take their text as argument 0, and the attribute each reads alone. `getByRole` takes it as `name`.
_TEXT_CALLS = {"getByText": (True, None), "getByLabel": (True, "aria-label"), "getByPlaceholder": (True, "placeholder"),
               "getByTitle": (True, "title"), "getByAltText": (True, "alt"), "toContainText": (False, None)}
_ATTRS = ("aria-label", "placeholder", "title", "alt")
_KEY = re.compile(r"""(?:([A-Za-z_$][\w$]*)|"([^"\n]+)"|'([^'\n]+)')\s*:\s*$""")
_NAME = re.compile(r"([A-Za-z_$][\w$]*)\s*$")
_CLOSE = {")": "(", "]": "[", "}": "{"}


class _Frame:
    __slots__ = ("kind", "name", "open", "close", "commas", "parent")

    def __init__(self, kind, name, open_, parent):
        self.kind, self.name, self.open, self.close, self.commas, self.parent = kind, name, open_, None, [], parent


def string_frames(text):
    """{offset of a string's opening quote: the innermost bracket frame holding it (or None)}. Strings and comments
    are skipped whole, so a bracket inside one opens nothing; an unmatched closer is ignored. A regex literal holding
    an unmatched bracket or a quote can fool it, which leaves a string read as an exact use."""
    out, stack, i, n = {}, [], 0, len(text)
    while i < n:
        c, two = text[i], text[i:i + 2]
        if two == "//":
            i = text.find("\n", i)
            i = n if i < 0 else i
        elif two == "/*":
            i = text.find("*/", i + 2)
            i = n if i < 0 else i + 2
        elif c in "'\"`":
            start, i = i, i + 1
            while i < n and text[i] != c and (c == "`" or text[i] != "\n"):
                i += 2 if text[i] == "\\" else 1
            out[start] = stack[-1] if stack else None
            i += 1
        elif c == "\\":
            i += 2
        else:
            if c in "([{":
                m = _NAME.search(text[max(0, i - 60):i]) if c == "(" else None
                stack.append(_Frame(c, m.group(1) if m else None, i, stack[-1] if stack else None))
            elif c in _CLOSE and stack and stack[-1].kind == _CLOSE[c]:
                stack.pop().close = i
            elif c == "," and stack:
                stack[-1].commas.append(i)
            i += 1
    return out


def use_at(text, frames, offset):
    """The `Use` of the string whose opening quote sits at `offset`, from the call it is an argument of."""
    frame = frames.get(offset)
    if frame is None:
        return EXACT
    call, fold, attr, sub = None, True, None, False
    if frame.kind == "(" and frame.name in _TEXT_CALLS and not [c for c in frame.commas if c < offset]:
        call, (fold, attr), sub = frame, _TEXT_CALLS[frame.name], True
    elif frame.kind == "{":
        key = _KEY.search(text[max(0, offset - 60):offset])
        key = next((g for g in key.groups() if g), None) if key else None
        parent = frame.parent if frame.parent and frame.parent.kind == "(" else None
        if key == "name" and parent is not None and parent.name == "getByRole":
            call, sub = parent, True
        elif key in ("hasText", "hasNotText"):
            return Use("sub", True, None)
    if not sub:
        return EXACT
    span = text[call.open:call.close if call.close is not None else len(text)]
    if re.search(r"\bexact\s*:\s*true\b", span):
        return Use("exact", False, attr)
    return Use("sub", fold or bool(re.search(r"\bignoreCase\s*:\s*true\b", span)), attr)


def named_uses(body, path=None):
    """[(raw, Lit, line number, Use, from_regex)]: each whole quoted string and regex-literal body a consumer file
    names, and how the call around it matches it. Comment text renders nothing and names nothing."""
    marks = has_line_comments(path) if path else True
    masked = mask_comments(body, marks)
    env = file_env(masked, path or "consumer.ts")
    text = "\n".join(masked)
    frames, out, base = string_frames(text), [], 0
    for n, line in enumerate(masked, 1):
        found = {}
        for start, body_text, template in scan_quoted(line):
            use = use_at(text, frames, base + start)
            for lit in raw_pats(body_text, env, template=template):
                found[(lit.pat, use, False)] = lit
        for m in _REGEX.finditer(line):
            raw = m.group(1)
            whole = raw.startswith("^") or (raw.endswith("$") and not raw.endswith("\\$"))  # an anchor ties it to a string's edge
            raw = raw[1:] if raw.startswith("^") else raw
            raw = raw[:-1] if raw.endswith("$") and not raw.endswith("\\$") else raw
            t = re.sub(r"\\(.)", r"\1", raw).strip()
            if not t:
                continue
            use = EXACT if whole else Use("sub", "i" in m.group(0).rsplit("/", 1)[1], None)
            found[((t,), use, True)] = Lit(t, (t,))
        out += [(lit.raw, lit, n, use, rx) for (_, use, rx), lit in found.items()]
        base += len(line) + 1
    return out


def norm(s, fold):
    """`s` as a locator reads it: whitespace collapsed, and case ignored when `fold`."""
    s = " ".join(s.split())
    return s.casefold() if fold else s


def mask_comments(lines, line_comments=True):
    """The lines with comment text blanked to spaces (columns kept); strings are kept whole, so a `//` in one stays."""
    out, in_block, quote = [], False, None
    for line in lines:
        res, i, n = [], 0, len(line)
        while i < n:
            c, two = line[i], line[i:i + 2]
            if in_block:
                in_block = two != "*/"
                res.append(" " if in_block else "  ")
                i += 1 if in_block else 2
            elif quote:
                res.append(c)
                if c == "\\" and i + 1 < n:
                    res.append(line[i + 1])
                    i += 2
                    continue
                quote = None if c == quote else quote
                i += 1
            elif two == "/*":
                in_block = True
                res.append("  ")
                i += 2
            elif line_comments and two == "//":
                res.append(" " * (n - i))
                break
            else:
                quote = c if c in "'\"`" else None
                res.append(c)
                i += 1
        quote = quote if quote == "`" else None
        out.append("".join(res))
    return out


def has_line_comments(path):
    return not path.endswith(".css")


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)")


def parse_diff(text):
    """{source path: (removed lines, added [(new line number, text)], hunks)} from a unified diff. A hunk is
    [(old line number, text, removed?)]: the old side, context lines included."""
    files, old, new, hunk, no, nno = {}, None, None, None, 0, 0
    for line in text.splitlines():
        m = _HUNK.match(line)
        if m and (new or old):
            hunk, no, nno = [], int(m.group(1)) + (1 if m.group(2) == "0" else 0), int(m.group(3))
            files[new or old][2].append(hunk)
        elif line.startswith("--- "):
            old = line[4:].strip()
            old = old[2:] if old.startswith("a/") else None
        elif line.startswith("+++ "):
            new = line[4:].strip()
            new = new[2:] if new.startswith("b/") else None
            path = new or old
            if path:
                files.setdefault(path, ([], [], []))
            hunk = None
        elif hunk is not None and line[:1] in ("-", "+", " "):
            path = new or old
            if line[0] == "+":
                files[path][1].append((nno, line[1:]))
                nno += 1
                continue
            hunk.append((no, line[1:], line[0] == "-"))
            no += 1
            nno += line[0] == " "
            if line[0] == "-":
                files[path][0].append(line[1:])
    return files


def git(repo, *args):
    r = _git_run.run(args, prefix=("-C", repo), timeout=None)
    return r.returncode, r.text


def read_diff(repo, base):
    """(diff text, merge-base sha)."""
    code, mb = git(repo, "merge-base", "HEAD", base)
    if code != 0:
        sys.exit("drift_scan: no merge-base between HEAD and %s" % base)
    _, text = git(repo, "diff", "-U0", "--relative", "--no-color", "--no-ext-diff", mb.strip())
    return text, mb.strip()


def removed_code(path, hunks, old_text):
    """The removed lines of one file with comment text blanked. The old file (when known) says which old lines are
    comment; a removed line the old file does not match, or no old file, falls back to lexing each hunk's old side."""
    marks = has_line_comments(path)
    whole = mask_comments(old_text.splitlines(), marks) if old_text is not None else None
    raw = old_text.splitlines() if old_text is not None else []
    out = []
    for hunk in hunks:
        side = mask_comments([t for _, t, _ in hunk], marks)
        for (n, text, gone), masked in zip(hunk, side):
            if not gone:
                continue
            out.append(whole[n - 1] if whole is not None and 0 < n <= len(raw) and raw[n - 1] == text else masked)
    return out


def added_code(path, added, new_text):
    """The added lines of one file with comment text blanked. The new file (when known) says which new lines are
    comment; an added line it does not match, or no new file, falls back to lexing each run of added lines."""
    marks = has_line_comments(path)
    raw = new_text.splitlines() if new_text is not None else []
    whole = mask_comments(raw, marks) if raw else None
    runs, out = [], []
    for n, text in added:
        if runs and runs[-1][-1][0] == n - 1:
            runs[-1].append((n, text))
        else:
            runs.append([(n, text)])
    for run in runs:
        side = mask_comments([t for _, t in run], marks)
        for (n, text), masked in zip(run, side):
            out.append(whole[n - 1] if whole is not None and 0 < n <= len(raw) and raw[n - 1] == text else masked)
    return out


def dropped(files, cfg, paths, old_text=lambda path: None, new_text=lambda path: None):
    """[Drop] removed from a source file and not rendered by it any more: its added lines and its other lines render
    none of it."""
    minlen = cfg.get("min_length", 1)
    ignore = [re.compile(p) for p in cfg.get("ignore", [])]
    out = []
    for path, (removed, added, hunks) in files.items():
        if (not matches(path, cfg["sources"]) or _TEST_FILE.search(path)
                or (paths and not any(path == p or matches(path, [p]) for p in paths))):
            continue
        old_raw, new_raw = old_text(path), new_text(path)
        old_lines = old_raw.splitlines() if old_raw is not None else [t for hunk in hunks for _, t, _ in hunk]
        old_env = file_env(old_lines, path)
        new_lines = new_raw.splitlines() if new_raw is not None else [t for _, t in added]
        new_env = file_env(new_lines, path)
        kept = []
        for line in added_code(path, added, new_text(path)):
            kept += line_lits(line, new_env)
        if new_raw is not None:
            for line in mask_comments(new_raw.splitlines(), has_line_comments(path)):
                kept += line_lits(line, new_env)
        kept_pats = [lit.pat for lit in kept]
        by_raw, wide_of, narrow_of = {}, {}, {}
        for line in removed_code(path, hunks, old_text(path)):
            for lit in line_lits(line, old_env):
                by_raw.setdefault(lit.raw, [])
                if lit.pat not in by_raw[lit.raw]:
                    by_raw[lit.raw].append(lit.pat)
                (wide_of if lit.wide else narrow_of).setdefault(lit.raw, set()).add(lit.pat)
        for raw, pats in by_raw.items():
            if len(raw) < minlen or any(p.search(raw) for p in ignore):
                continue
            left = tuple(pat for pat in pats if not any(translates(k, pat) for k in kept_pats))
            if left:
                out.append(Drop(raw, left, path, frozenset(pat for pat in left if pat in wide_of.get(raw, ()) and pat not in narrow_of.get(raw, ()))))
    return out


def consumer_files(repo, cfg):
    _, listing = git(repo, "ls-files")
    return [p for p in listing.splitlines() if matches(p, cfg["consumers"])]


def read_lines(repo, path):
    try:
        with open(os.path.join(repo, path), encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return None


class Holders:
    """Which other source files hold a removed literal for a consumer line's `Use`. A source file's literals are read
    once, with comment text blanked (it holds nothing), templates rendered from its bindings, and so are its
    `aria-label`/`placeholder`/`title`/`alt` values."""

    def __init__(self, repo, cfg, files):
        self.repo, self.files = repo, files
        self.sources = [p for p in git(repo, "ls-files")[1].splitlines() if matches(p, cfg["sources"]) and not _TEST_FILE.search(p)]
        self._text, self._lits, self._attrs, self._added, self._env = {}, {}, {}, {}, {}

    def text(self, path):
        if path not in self._text:
            body = read_lines(self.repo, path)
            self._text[path] = None if body is None else "\n".join(body)
        return self._text[path]

    def env(self, path):
        if path not in self._env:
            self._env[path] = file_env((self.text(path) or "").splitlines(), path)
        return self._env[path]

    def lits(self, path):
        """The literals of a source file's working tree, comments blanked, templates rendered."""
        if path not in self._lits:
            body = (self.text(path) or "").splitlines()
            env = self.env(path)
            self._lits[path] = [lit for line in mask_comments(body, has_line_comments(path)) for lit in line_lits(line, env)]
        return self._lits[path]

    def attrs(self, path, attr):
        """The values a source file gives `attr`, comments blanked, templates rendered."""
        if path not in self._attrs:
            body = (self.text(path) or "").splitlines()
            env = self.env(path)
            found = {}
            for line in mask_comments(body, has_line_comments(path)):
                for m in _ATTR.finditer(line):
                    for lit in raw_pats(_first_group(m.groups()[1:]), env, template=(m.group(4) is not None)):
                        found.setdefault(m.group(1), []).append(lit)
            self._attrs[path] = found
        return self._attrs[path].get(attr, [])

    def added(self, path):
        """The literals a diff's added lines put in a source file."""
        if path not in self._added:
            env = self.env(path)
            self._added[path] = [lit for line in added_code(path, self.files[path][1], self.text(path)) for lit in line_lits(line, env)]
        return self._added[path]

    def of(self, src, use, probe):
        """(by, others): the source files that hold the literal `probe` names for `use`, and the other sources that
        render it. `by` is `[src]` when only `src` itself still holds it (a longer string of its own). A literal is held
        when another source's added lines hold it or exactly one other source does (several make it a common word);
        for an attribute call the one other source that has it in that attribute holds it, however many hold it as
        text."""
        t_probe = pat_text(probe.pat)
        if use.mode != "exact":
            needle = norm(t_probe if t_probe is not None else probe.raw, use.fold)
            edges = re.compile(r"(?<![\w/-])(?<!\w\.)" + re.escape(needle) + r"(?![\w/-])(?!\.\w)")

        def fits(lit, certain):
            """Whether `lit` renders the probe; with `certain`, a wide pattern or probe never does in exact mode, nor by shape."""
            loose = not certain or not (lit.wide or probe.wide)
            if use.mode == "exact":
                return loose and pats_relate(lit.pat, probe.pat)
            s = pat_text(lit.pat)
            if s is not None:
                return edges.search(norm(s, use.fold)) is not None
            if probe.pat and lit.pat == probe.pat and loose:
                return True
            return any(edges.search(norm(p, use.fold)) is not None for p in lit.pat if p is not None)

        def has(lit):
            return fits(lit, True)

        def may(lit):
            return fits(lit, False)

        def sure_one(paths, lits_of):
            """The one source that holds the literal when no other might render it: a wide pattern that fits the literal
            only possibly keeps a source from being the one, since the scan cannot rule it out."""
            maybe = [p for p in paths if any(may(lit) for lit in lits_of(p))]
            return maybe if len(maybe) == 1 and any(has(lit) for lit in lits_of(maybe[0])) else None, maybe

        near = [p for p in self.sources if p != src and self.text(p) is not None]
        moved = sorted(p for p in self.files if p in near and any(has(lit) for lit in self.added(p)))
        if moved:
            return moved, []
        one, others = sure_one(sorted(near), self.lits)
        if one:
            return one, others
        if use.mode == "sub" and self.text(src) is not None and any(has(lit) for lit in self.lits(src)):
            return [src], others
        if use.attr:
            one, by_attr = sure_one(sorted(near), lambda p: self.attrs(p, use.attr))
            if one:
                return one, by_attr
            return [], by_attr if by_attr else others
        return [], others


def main(argv=None):
    ap = _Parser(prog="drift_scan.py", add_help=False)
    ap.add_argument("--repo", default=None)
    ap.add_argument("--base", default="main")
    ap.add_argument("--diff-file", default=None)
    ap.add_argument("--paths", nargs="+", default=[])
    args = ap.parse_args(argv)
    repo = args.repo or harness_root()
    cfg = adaptation.get(os.path.join(repo, ".claude"), "drift_scan")
    if not cfg:
        print("drift_scan: not configured")
        return 0
    if not (isinstance(cfg.get("sources"), list) and isinstance(cfg.get("consumers"), list)):
        print("drift_scan: drift_scan needs `sources` and `consumers` lists\naccepts: %s\nexample: %s" % (ACCEPTS, EXAMPLE),
              file=sys.stderr)
        return 2
    mb = None
    if args.diff_file:
        with open(args.diff_file, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    else:
        text, mb = read_diff(repo, args.base)
    files = parse_diff(text)
    old_cache, new_cache = {}, {}

    def old_text(path):
        if path not in old_cache:
            old_cache[path] = None
            if mb:
                code, out = git(repo, "show", "%s:./%s" % (mb, path))
                if code == 0:
                    old_cache[path] = out
        return old_cache[path]

    def new_text(path):
        if path not in new_cache:
            new_cache[path] = "\n".join(read_lines(repo, path) or []) or None
        return new_cache[path]

    drops = dropped(files, cfg, args.paths, old_text, new_text)
    consumers = consumer_files(repo, cfg)
    named, all_named = {}, []
    for path in consumers:
        body = read_lines(repo, path) or []
        for raw, lit, n, use, rx in named_uses(body, path):
            entry = (path, n, use, lit, rx)
            named.setdefault(raw, []).append(entry)
            all_named.append(entry)
    templated = [e for e in all_named if "${" in e[3].raw]
    holders = Holders(repo, cfg, files)

    def consumer_match(drop, entry):
        lit, rx = entry[3], entry[4]
        e_text = pat_text(lit.pat)
        d_texts = [pat_text(dp) for dp in drop.pats]
        if rx:
            return any(t is not None and t == lit.raw for t in d_texts)
        if e_text is not None:
            return any(t == e_text if t is not None else pat_accepts(dp, e_text) for dp, t in zip(drop.pats, d_texts))
        return any(t is None and dp == lit.pat for dp, t in zip(drop.pats, d_texts))

    def candidates_for(drop):
        if len(drop.pats) == 1 and pat_text(drop.pats[0]) is not None:
            text = pat_text(drop.pats[0])
            found = {}
            for e in named.get(text, ()):
                if consumer_match(drop, e):
                    found[id(e)] = e
            for e in templated:
                if consumer_match(drop, e):
                    found[id(e)] = e
            return list(found.values())
        return [e for e in all_named if consumer_match(drop, e)]

    hits, notes = {}, []
    for drop in drops:
        cands = candidates_for(drop)
        held, count = set(), 0
        for path, n, use, clit, _rx in cands:
            if pat_text(clit.pat) is not None:
                text = pat_text(clit.pat)
                fits = [dp for dp in drop.pats if pat_accepts(dp, text)]
                probe = Lit(clit.raw, clit.pat, clit.wide or bool(fits) and all(dp in drop.wide for dp in fits))
            elif len(drop.pats) == 1 and pat_text(drop.pats[0]) is not None:
                probe = Lit(drop.raw, drop.pats[0], drop.pats[0] in drop.wide)
            else:
                probe = Lit(clit.raw, clit.pat, clit.wide or clit.pat in drop.wide)
            by, others = holders.of(drop.src, use, probe)
            if by == [drop.src]:
                continue
            if by:
                held.update(by)
                count += 1
                continue
            entry = hits.setdefault((drop.raw, drop.src), ({}, set()))
            entry[0].setdefault(path, []).append(n)
            entry[1].update(others)
        if held:
            notes.append((drop.raw, drop.src, sorted(held), count))
    shown = 0
    for drop in drops:
        if (drop.raw, drop.src) not in hits:
            continue
        where, others = hits[(drop.raw, drop.src)]
        sharing = ""
        if others:
            names = sorted(others)
            sharing = "; %d other source file(s) render it (%s%s)" % (
                len(names), ", ".join(names[:3]), ", +%d more" % (len(names) - 3) if len(names) > 3 else "")
        refs = " ".join("%s:%s" % (path, ",".join(str(n) for n in sorted(set(nums)))) for path, nums in sorted(where.items()))
        print('drift: "%s" left %s%s; still in %s' % (drop.raw, drop.src, sharing, refs))
        shown += sum(len(set(nums)) for nums in where.values())
    for lit, src, where, count in notes:
        print('held: "%s" left %s; %s still holds it%s; %d consumer line(s) not listed'
              % (lit, src, where[0], " (+%d more)" % (len(where) - 1) if len(where) > 1 else "", count))
    print("drift_scan: %d literal(s) removed from sources, %d still named in %d consumer line(s), %d consumer file(s) scanned%s"
          % (len(drops), len(hits), shown, len(consumers),
             ", %d moved to another source file" % len(notes) if notes else ""))
    return 1 if hits else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
