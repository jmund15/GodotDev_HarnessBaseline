"""The floor's one shell lexer (T1). Every floor module reads a shell command through it:

    lex(command)               -> [Segment]  each simple command: words, redirects, heredocs, substitutions, the
                                             operator that ends it, its source span
    parse(command)             -> Parsed(segments, tree, closers)  the same segments and the structure bash gives
                                  them: lists, and-or chains, pipelines, `&` jobs, `( )`/`{ }` groups,
                                  if/while/until/for/case, functions; tree None when the command does not parse.
                                  `closers` maps each closing segment's start (`}`, `fi`, `done`, `esac`, the redirect
                                  after a `( )`) to the start of the first segment the compound it closes holds: the
                                  segment its opening word begins (`if`, `{`, `while`, `case`), and for a `( )` group
                                  the first segment inside it, never the `(` itself. The walk places the compound's
                                  redirections there (`_shell_walk.LiteralValues.entry`), since bash opens them
                                  before the body runs
    walk(command)              -> (kind, text, [Segment], depth) for the command and every body it runs: `$(...)`,
                                  backticks, `<(...)`, `bash -c`, `eval`, `watch`, `cmd /c`, `pwsh -Command`, and a
                                  heredoc fed to a shell
    simples(node)              -> [Simple]  every simple command of a parsed tree, in source order
    options(args, ...)         -> Options  GNU/git option parsing: bundled and split short flags, a value in the
                                  bundle or the next word, unique long prefixes, `--name=value`, options after
                                  operands, `--`; the index of each value's word and of each operand. The one
                                  reader of a program's option table (`_shell_writes._PROGRAMS`, `_git_options`)
    python_commands(program)   -> [str]  the shell command of each process a Python program's launch call starts
    ps_param(word, name)       -> bool  a PowerShell parameter spelled by any prefix, `-Name:value` included
    cmd_switches(words)        -> set   cmd.exe switches: `/S`, `//S` (Git Bash), `/F/S/Q`, `-S` for a tool taking `-`
    rule_matches(body, text)   -> bool  the client's wildcard match of an allow rule's parenthesised text against one
                                  subcommand's text

A word's `value` is what the shell passes (quotes removed, escapes applied; a substitution stays as its source text,
so a reader sees it is not literal), `text` keeps backslashes (a Windows path), `raw` is the source, and `quoting`
says how each character of `value` was quoted, which `_shell_walk.literal_word` reads. Quoted text is
one word, so `grep "rm -rf"` holds no `rm` word while `"rm" -rf` does. A heredoc body is data unless a shell reads
it; its `$(...)` still runs when the delimiter is unquoted. PowerShell text (a `PowerShellText` command, or a body
`walk` reads as `pwsh`) adds its here-strings: `@'...'@` and `@"..."@` are one word, recorded as a heredoc whose
reader is the shell or `Invoke-Expression` that runs it (none: data); a `$(...)` in `@"..."@` runs. An unterminated quote is a literal character, so a malformed
command still splits at every separator and can only over-block. Stdlib only.
"""
import ast
import os
import re
import shlex
import sys
import warnings
from collections import Counter, namedtuple

# `quoting`: one character per character of `value`, how the shell quoted it: `u` unquoted (split, globbed, brace- and
# tilde-expanded), `d` inside double quotes (expanded, never split), `s` literal (single quotes, `$'...'`, a backslash).
# `parts`: the word's lexical parts in order as `(text, kind)`, `kind` its quoting class (`u` unquoted, `s` literal,
# `d` double-quoted). A reader expands inside one part only, so a `$` of one part is never read with the text of
# another; an empty quoted fragment (`""`) is a zero-width part.
Word = namedtuple("Word", "value text raw start end quoting parts", defaults=((),))
Redirect = namedtuple("Redirect", "op target start end")
Heredoc = namedtuple("Heredoc", "delimiter quoted body start end reader")
# `current`: bash 5.3's `${ cmd; }` and `${| cmd; }`, whose body runs in the parent shell, not a child.
Substitution = namedtuple("Substitution", "body start end current", defaults=(False,))
Segment = namedtuple("Segment", "words redirects heredocs substitutions start end op")
Op = namedtuple("Op", "op start")
Options = namedtuple("Options", "flags exact values operands where operand_at")

_BLANKS = " \t\r"
_CURRENT_OPEN = " \t\n|"  # what may follow `${` in a current-shell substitution
_OPERATORS = ("&&", "||", "|&", ";;&", ";;", ";&", "|", "&", ";", "(", ")")
_REDIRECT_OPS = ("&>>", "&>", "<<<", "<<-", "<<", "<>", "<&", ">>", ">&", ">|", "<", ">")
_WORD_STOP = set(_BLANKS) | set("\n;&|()<>")
_ANSI = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v",
         "\\": "\\", "'": "'", '"': '"', "?": "?"}
_MAX_DEPTH = 8

# Programs that run a quoted argument or stdin as shell code.
SHELLS = frozenset(("bash", "sh", "zsh", "dash", "ksh", "su", "flock", "script"))
POWERSHELLS = frozenset(("pwsh", "powershell"))
_SHELL_WORDS = SHELLS | POWERSHELLS


class PowerShellText(str):
    """A command PowerShell runs (a PowerShell tool call): `lex` and `walk` read it with PowerShell's here-strings."""


_HERE_OPEN = re.compile(r"@(['\"])[ \t]*\r?\n")
_EXPRESSION_RUNNERS = frozenset(("iex", "invoke-expression"))


def base(word):
    """The program name a word runs: basename, lowercase, without `.exe`."""
    return os.path.basename(str(word).replace("\\", "/")).lower().removesuffix(".exe")


class _Lexer:
    def __init__(self, s, pwsh=False):
        self.s, self.n, self.pwsh = s, len(s), pwsh
        self.here = {}  # id(Word) -> (the here-string's quote, its body start, its body end)

    # -- quoted and substituted spans -----------------------------------------------------------------------------
    def _squote_end(self, i):
        j = self.s.find("'", i)
        return self.n if j < 0 else j

    def _dquote_end(self, i):
        """Index of the `"` closing a double-quoted span whose text starts at `i`. A `${...}` in it holds its own quotes
        (`"${X:-"a"}"` is one span), as `_dquote` reads it."""
        s, n = self.s, self.n
        while i < n and s[i] != '"':
            if s[i] == "\\":
                i += 2
            elif s.startswith("${", i):
                i = self._brace_end(i + 2) + 1
            elif s.startswith("$(", i):
                i = self._paren_end(i + 2) + 1
            elif s[i] == "`":
                i = self._backtick_end(i + 1) + 1
            else:
                i += 1
        return min(i, n)

    def _backtick_end(self, i):
        s, n = self.s, self.n
        while i < n and s[i] != "`":
            i += 2 if s[i] == "\\" else 1
        return min(i, n)

    def _brace_end(self, i):
        depth, s, n = 1, self.s, self.n
        while i < n:
            if s[i] == "\\":
                i += 2
                continue
            if s[i] == "'":
                i = self._squote_end(i + 1) + 1
                continue
            if s[i] == '"':
                i = self._dquote_end(i + 1) + 1
                continue
            depth += (s[i] == "{") - (s[i] == "}")
            if depth == 0:
                return i
            i += 1
        return n

    def _brace(self, i, subs, limit=None):
        """Index of the `}` closing the `${` at `i`, recording in `subs` each body it runs. `${` then whitespace or `|`
        is bash 5.3's current-shell substitution: its text is one body. Any other `${...}` is a parameter expansion,
        which runs the bodies in its words (`${X:-$(...)}`). Before 5.3 the same text is a "bad substitution" error,
        so reading it as a body never hides a real expansion."""
        s = self.s
        end = self._brace_end(i + 2)
        if limit is not None:
            end = min(end, limit)
        opener = s[i + 2:i + 3]
        if opener and opener in _CURRENT_OPEN:
            start = i + 2 + (opener == "|")
            subs.append(Substitution(s[start:end], start, end, True))
        else:
            self._body_substitutions(i + 2, end, subs)
        return end

    def _paren_end(self, i):
        """Index of the `)` closing a `$(`/`<(`/`>(` whose body starts at `i`. A `)` inside `case ... esac` closes a
        pattern, not the substitution."""
        s, n = self.s, self.n
        depth = cases = 0
        while i < n:
            c = s[i]
            if c == "\\":
                i += 2
                continue
            if c == "'":
                i = self._squote_end(i + 1) + 1
                continue
            if c == '"':
                i = self._dquote_end(i + 1) + 1
                continue
            if c == "`":
                i = self._backtick_end(i + 1) + 1
                continue
            if s.startswith("$(", i):
                i = self._paren_end(i + 2) + 1
                continue
            if c in "ce" and (i == 0 or not (s[i - 1].isalnum() or s[i - 1] in "_-")):
                m = re.match(r"(case|esac)(?![\w-])", s[i:i + 5])
                if m:
                    cases += 1 if m.group(1) == "case" else -1 if cases else 0
                    i += 4
                    continue
            if c == "(":
                depth += 1
            elif c == ")":
                if cases:
                    pass
                elif depth:
                    depth -= 1
                else:
                    return i
            i += 1
        return n

    # -- one word ---------------------------------------------------------------------------------------------------
    def word(self, i, subs):
        """(Word, end) for the word starting at `i`; its substitution bodies are appended to `subs`."""
        s, n = self.s, self.n
        start, value, text, quoting, chunks = i, [], [], [], []
        marked = [0]  # value parts already given a quoting

        def push(chunk, kind, hard=True):
            """Record one lexical part; a run of plain characters of one kind joins the part before it. A part keeps
            its pieces in a list until the word is done and joins them once, so a long unquoted word appends one
            character per step instead of copying the part so far (F26)."""
            if not chunk and not hard:
                return
            if chunks and not hard and chunks[-1][0] == kind:
                chunks[-1][1].append(chunk)
            else:
                chunks.append([kind, [chunk]])

        def mark(kind):  # the value characters appended since the last mark were quoted as `kind`
            grown = 0
            for index in range(marked[0], len(value)):  # an index walk, so no list slice per character (F26)
                grown += len(value[index])
                push(value[index], kind, hard=False)
            quoting.append(kind * grown)
            marked[0] = len(value)
        while i < n:
            c = s[i]
            if c in "<>" and s.startswith("(", i + 1):
                end = self._paren_end(i + 2)
                subs.append(Substitution(s[i + 2:end], i + 2, end))
                value.append(s[i:end + 1])
                text.append(s[i:end + 1])
                mark("u")
                i = end + 1
                continue
            if c in _WORD_STOP:
                break
            if c == "\\":
                if s.startswith("\n", i + 1):
                    i += 2
                    continue
                value.append(s[i + 1:i + 2])
                text.append(s[i:i + 2])
                mark("s")
                i += 2
                continue
            if c in "'\"" or s.startswith(("$'", '$"'), i):
                opener = 2 if c == "$" else 1
                if self._quote_end(i + opener, s[i:i + opener].lstrip("$") if s[i + opener - 1] == '"'
                                   else s[i:i + opener]) >= n:
                    # An unterminated quote is a literal character, so the separators after it still split: a
                    # malformed command can only over-block.
                    value.append(c)
                    text.append(c)
                    mark("s")
                    i += 1
                elif s[i + opener - 1] == "'":
                    before = sum(map(len, value))
                    i = self._ansi(i + 2, value, text) if opener == 2 else self._literal(i + 1, value, text)
                    mark("s")
                    if sum(map(len, value)) == before:
                        push("", "s")  # an empty quoted fragment is still a word
                else:
                    before = sum(map(len, value))
                    i = self._dquote(i + opener, value, text, subs, quoting, push)
                    if sum(map(len, value)) == before:
                        push("", "d")
                    marked[0] = len(value)
                continue
            if s.startswith("$(", i) or c == "`":
                i = self._substitution(i, value, text, subs)
                mark("u")
                continue
            if s.startswith("${", i):
                end = self._brace(i, subs)
                value.append(s[i:end + 1])
                text.append(s[i:end + 1])
                mark("u")
                i = end + 1
                continue
            value.append(c)
            text.append(c)
            mark("u")
            i += 1
        i = min(i, n)
        parts = tuple(("".join(pieces), kind) for kind, pieces in chunks)  # each part joins once (F26)
        return Word("".join(value), "".join(text), s[start:i], start, i, "".join(quoting), parts), i

    def _quote_end(self, i, kind):
        """Index of the quote closing a `'`, `$'` or `"` span whose text starts at `i`; len when it never closes."""
        s, n = self.s, self.n
        if kind == '"':
            end = self._dquote_end(i)
        elif kind == "'":
            end = self._squote_end(i)
        else:
            end = i
            while end < n and s[end] != "'":
                end += 2 if s[end] == "\\" else 1
        return end if end < n and s[end] == kind[-1] else n

    def _literal(self, i, value, text):
        end = self._squote_end(i)
        value.append(self.s[i:end])
        text.append(self.s[i:end])
        return end + 1

    def _dollar_paren(self, i, subs, limit=None):
        """Index of the last `)` of the `$(...)` or `$((...))` at `i`, recording in `subs` each body it runs. `$((` is
        an arithmetic expansion, which runs no command, only when its parentheses close as `))`: then only the
        substitutions inside it are bodies. Bash reads any other `$((` text as a command substitution holding a
        subshell, and so does this. `limit` bounds a command substitution's body to an enclosing span."""
        s = self.s
        if s.startswith("$((", i):
            close = self._paren_end(i + 3)
            if s.startswith("))", close) and (limit is None or close < limit):
                self._body_substitutions(i + 3, close, subs)
                return close + 1
        end = self._paren_end(i + 2) if limit is None else min(self._paren_end(i + 2), limit)
        subs.append(Substitution(s[i + 2:end], i + 2, end))
        return end

    def _substitution(self, i, value, text, subs):
        s = self.s
        if s[i] == "`":
            end = self._backtick_end(i + 1)
            subs.append(Substitution(s[i + 1:end], i + 1, end))
        else:
            end = self._dollar_paren(i, subs)
        value.append(s[i:end + 1])
        text.append(s[i:end + 1])
        return end + 1

    def _dquote(self, i, value, text, subs, quoting, push):
        """A double-quoted span: an escaped `$`, backtick, quote or backslash is literal (`s`), the rest `d`. Its
        parts keep each escape and substitution its own part, so a reader joins no text across one."""
        s, n = self.s, self.n
        first = True
        while i < n and s[i] != '"':
            c = s[i]
            if c == "\\" and i + 1 < n:
                nxt = s[i + 1]
                if nxt in '$`"\\\n':
                    value.append("" if nxt == "\n" else nxt)
                    quoting.append("" if nxt == "\n" else "s")
                    if nxt != "\n":
                        push(nxt, "s", hard=first)
                        first = False
                else:
                    value.append(s[i:i + 2])
                    quoting.append("dd")
                    push(s[i:i + 2], "d", hard=first)
                    first = False
                text.append(s[i:i + 2])
                i += 2
            elif s.startswith("$(", i) or c == "`":
                i = self._substitution(i, value, text, subs)
                quoting.append("d" * len(value[-1]))
                push(value[-1], "d", hard=first)
                first = False
            elif s.startswith("${", i):
                end = self._brace(i, subs)
                value.append(s[i:end + 1])
                text.append(s[i:end + 1])
                quoting.append("d" * len(value[-1]))
                push(value[-1], "d", hard=first)
                first = False
                i = end + 1
            else:
                value.append(c)
                text.append(c)
                quoting.append("d")
                push(c, "d", hard=first)
                first = False
                i += 1
        return i + 1

    def _ansi(self, i, value, text):
        s, n = self.s, self.n
        start = i
        while i < n and s[i] != "'":
            if s[i] == "\\" and i + 1 < n:
                esc = s[i + 1]
                m = re.match(r"x([0-9A-Fa-f]{1,2})|([0-7]{1,3})|u([0-9A-Fa-f]{1,4})", s[i + 1:i + 6])
                if esc in _ANSI:
                    value.append(_ANSI[esc])
                    i += 2
                elif m:
                    value.append(chr(int(m.group(1) or m.group(3), 16) if not m.group(2) else int(m.group(2), 8)))
                    i += 1 + len(m.group(0))
                else:
                    value.append(s[i:i + 2])
                    i += 2
            else:
                value.append(s[i])
                i += 1
        text.append(s[start:i])
        return i + 1

    # -- the command ------------------------------------------------------------------------------------------------
    def run(self):
        s, n = self.s, self.n
        segments, pending = [], []
        self.stream = []  # the segments and the operators between them, in source order: what `parse` reads
        cur = self._fresh()
        i = 0
        while i < n:
            c = s[i]
            if c in _BLANKS:
                i += 1
            elif c == "\\" and s.startswith("\n", i + 1):
                i += 2
            elif c == "#":
                j = s.find("\n", i)
                i = n if j < 0 else j
            elif c == "\n":
                self._close(segments, cur, "\n", i)
                cur = self._fresh()
                i = self._heredoc_bodies(i + 1, pending)
            elif c in "<>" and not s.startswith("(", i + 1) or s.startswith("&>", i):
                i = self._redirect(i, i, cur, pending)
            else:
                op = next((o for o in _OPERATORS if s.startswith(o, i)), None)
                if op:
                    self._close(segments, cur, op, i)
                    cur = self._fresh()
                    i += len(op)
                    continue
                here = self._here_string(i, cur) if self.pwsh else None
                if here is not None:
                    i = here
                    continue
                word, end = self.word(i, cur["subs"])
                if word.raw.isdigit() and end < n and s[end] in "<>" and not s.startswith("(", end + 1):
                    i = self._redirect(end, i, cur, pending)
                    continue
                cur["words"].append(word)
                self._span(cur, word.start, word.end)
                i = end
        self._close(segments, cur, "", n)
        if pending:
            self._heredoc_bodies(n, pending)
        if self.here:
            self._here_readers(segments)
        return self._frozen(segments)

    def _frozen(self, segments):
        """`segments` with each list frozen to a tuple, and `self.stream` naming the same frozen segments: the memo
        hands every reader the same segments, so an edit to one is an error rather than the next reader's surprise."""
        originals = list(segments)
        frozen = {id(segment): segment._replace(words=tuple(segment.words), redirects=tuple(segment.redirects),
                                                heredocs=tuple(segment.heredocs),
                                                substitutions=tuple(segment.substitutions)) for segment in originals}
        segments[:] = [frozen[id(segment)] for segment in originals]
        self.stream = [frozen.get(id(item), item) for item in self.stream]
        return segments

    def _here_string(self, i, cur):
        """The end of the PowerShell here-string opening at `i` (its closing quote and `@` start a line), or None.
        Its body is one word; an `@"..."@` body's `$(...)` runs, so each is a substitution."""
        s = self.s
        opened = _HERE_OPEN.match(s, i)
        if not opened:
            return None
        quote = opened.group(1)
        close = s.find("\n" + quote + "@", opened.end() - 1)
        if close < 0:
            return None
        start, end = opened.end(), close + 3
        body = s[start:max(start, close)].removesuffix("\r")
        word = Word(body, body, s[i:end], i, end, "s" * len(body), ((body, "s"),))  # its one lexical part (F22)
        self.here[id(word)] = (quote, start, max(start, close))
        cur["words"].append(word)
        self._span(cur, i, end)
        if quote == '"':
            k = start
            while k < close:
                if s.startswith("$(", k) and s[k - 1:k] != "`":
                    stop = min(self._paren_end(k + 2), close)
                    cur["subs"].append(Substitution(s[k + 2:stop], k + 2, stop))
                    k = stop + 1
                else:
                    k += 1
        return end

    def _here_readers(self, segments):
        """Record each here-string as a heredoc of its segment, read by the program that runs it: `Invoke-Expression`
        (or `iex`) naming it, or a shell or `Invoke-Expression` its segment pipes into."""
        for k, seg in enumerate(segments):
            values = [w.value for w in seg.words]
            at = command_index(values)
            head = base(values[at]) if at < len(values) else ""
            for word in seg.words:
                if id(word) not in self.here:
                    continue
                quote, start, end = self.here[id(word)]
                reader = "pwsh" if head in _EXPRESSION_RUNNERS else ""
                if not reader and seg.op in ("|", "|&") and k + 1 < len(segments):
                    nxt = [w.value for w in segments[k + 1].words]
                    j = command_index(nxt)
                    reader = base(nxt[j]) if j < len(nxt) else ""
                    reader = "pwsh" if reader in _EXPRESSION_RUNNERS else reader
                seg.heredocs.append(Heredoc(quote + "@", quote == "'", self.s[start:end], word.start, word.end,
                                            reader))

    @staticmethod
    def _fresh():
        return {"words": [], "redirects": [], "heredocs": [], "subs": [], "start": None, "end": None}

    @staticmethod
    def _span(cur, start, end):
        cur["start"] = start if cur["start"] is None else cur["start"]
        cur["end"] = end

    def _close(self, segments, cur, op, at):
        if cur["words"] or cur["redirects"]:
            segments.append(Segment(cur["words"], cur["redirects"], cur["heredocs"], cur["subs"],
                                    cur["start"], cur["end"], op))
            self.stream.append(segments[-1])
        if op:
            self.stream.append(Op(op, at))

    def _redirect(self, i, start, cur, pending):
        s, n = self.s, self.n
        op = next(o for o in _REDIRECT_OPS if s.startswith(o, i))
        i += len(op)
        if op in ("<&", ">&") and i < n and (s[i].isdigit() or s[i] == "-"):
            while i < n and (s[i].isdigit() or s[i] == "-"):
                i += 1
            cur["redirects"].append(Redirect(op, None, start, i))
            self._span(cur, start, i)
            return i
        while i < n and s[i] in _BLANKS:
            i += 1
        target = None
        if i < n and (s[i] not in _WORD_STOP or s.startswith(("<(", ">("), i)):  # `< <(cmd)` reads cmd's output
            target, i = self.word(i, cur["subs"])
        cur["redirects"].append(Redirect(op, target, start, i))
        self._span(cur, start, i)
        if op in ("<<", "<<-") and target is not None:
            reader = next((w.value for w in reversed(cur["words"]) if not w.value.startswith("-")), "")
            pending.append((cur["heredocs"], cur["subs"], target.value, any(q in target.raw for q in "'\"\\"),
                            base(reader)))
        return i

    def _heredoc_bodies(self, i, pending):
        s, n = self.s, self.n
        while pending:
            into, subs, delimiter, quoted, reader = pending.pop(0)
            start = end = i
            while i < n:
                j = s.find("\n", i)
                line_end = n if j < 0 else j
                if s[i:line_end].strip() == delimiter:
                    end = i
                    i = n if j < 0 else j + 1
                    break
                i = n if j < 0 else j + 1
                end = i
            into.append(Heredoc(delimiter, quoted, s[start:end], start, end, reader))
            if not quoted:
                self._body_substitutions(start, end, subs)
        return i

    def _body_substitutions(self, i, end, subs):
        """Each `$(...)` and backtick body in `s[i:end]`, a span the shell expands as a whole (an unquoted heredoc body,
        a `${...}` expansion): each runs, whoever reads the span."""
        s = self.s
        while i < end:
            if s[i] == "\\":
                i += 2
            elif s.startswith("$(", i):
                i = self._dollar_paren(i, subs, end) + 1
            elif s.startswith("${", i) and s[i + 2:i + 3] and s[i + 2] in _CURRENT_OPEN:
                i = self._brace(i, subs, end) + 1
            elif s[i] == "`":
                close = min(self._backtick_end(i + 1), end)
                subs.append(Substitution(s[i + 1:close], i + 1, close))
                i = close + 1
            else:
                i += 1


# Every hook of one dispatch reads the same command, and the readers re-lex it about 27 times a call: the memo reads
# each text once. A hit hands each reader its own outer list; no reader edits a segment it got.
_MEMO_SIZE = 256
_MEMO = {}


def _remembered(key, read):
    hit = _MEMO.get(key)
    if hit is None:
        if len(_MEMO) >= _MEMO_SIZE:
            del _MEMO[next(iter(_MEMO))]
        hit = _MEMO[key] = read()
    return hit


def lex(command, kind=None):
    """The simple commands of `command`, in source order (module docstring). `kind` "pwsh", or a `PowerShellText`
    command, reads PowerShell's here-strings."""
    pwsh = kind == "pwsh" or (kind is None and isinstance(command, PowerShellText))
    text = str(command or "")
    return list(_remembered(("lex", text, pwsh), lambda: _Lexer(text, pwsh).run()))


# -- the command's structure -----------------------------------------------------------------------------------------
# Each node names the shell construct it is; `parse` builds them from the lexer's stream, so a reader of a variable or
# the shell's directory reads grouping, branching and looping from here, never from a segment's head word.
CommandList = namedtuple("CommandList", "items")         # [(AndOr, terminator)]: `;`, newline, `&` (a background job)
AndOr = namedtuple("AndOr", "first rest")                 # Pipeline, [("&&" | "||", Pipeline)]
Pipeline = namedtuple("Pipeline", "commands negated")     # more than one command: each runs in a subshell
Simple = namedtuple("Simple", "segment at")               # a simple command: its segment, its first word after reserved ones
Group = namedtuple("Group", "kind body")                  # "subshell" `( )` or "brace" `{ }`
If = namedtuple("If", "branches orelse")                  # [(condition, body)], else body or None
Loop = namedtuple("Loop", "kind head body segments")      # while/until (head: condition), for/select (head: an `(( ))`
                                                          # header or None); segments: every segment the loop spans
Case = namedtuple("Case", "subject clauses")              # the `case WORD` segment; [(body, ";;" | ";&" | ";;&" | "")]
Function = namedtuple("Function", "name body segments")  # runs only when called; `name` is the word it shadows
Opaque = namedtuple("Opaque", "segments")                 # `(( ))`, `[[ ]]`, `NAME=(...)`: runs here, sets only names it names
Parsed = namedtuple("Parsed", "segments tree closers", defaults=(None,))  # the module header's `parse` line

_CLOSERS = frozenset(("then", "elif", "else", "fi", "do", "done", "esac", "}"))
_CASE_ENDS = frozenset((";;", ";&", ";;&"))
_LIST_ENDS = _CASE_ENDS | {")"}


class _Unparsed(Exception):
    pass


class _Parser:
    """bash's grammar over the lexer's stream, at a cursor: stream item `i`, word `k` of a segment item. A reserved
    word counts only unquoted and in command position, so `echo }` closes nothing."""

    def __init__(self, stream):
        self.stream, self.i, self.k = stream, 0, 0
        self.closers = {}

    def close(self, want, entry):
        """Take the closing word `want` of the compound that starts at `entry` and record its segment's owner."""
        segment = self.peek()
        self.take_word(want, last=True)
        self.closers[segment.start] = entry

    def entry(self, begin):
        """The start of the first segment a compound beginning at stream item `begin` holds."""
        return next(item.start for item in self.stream[begin:] if isinstance(item, Segment))

    def peek(self):
        while self.i < len(self.stream):
            item = self.stream[self.i]
            if isinstance(item, Op) or self.k < len(item.words) or (self.k == 0 and not item.words):
                return item
            self.i, self.k = self.i + 1, 0
        return None

    def op(self):
        item = self.peek()
        return item.op if isinstance(item, Op) else None

    def take_op(self, *want):
        if self.op() not in want:
            raise _Unparsed
        self.i += 1
        return self.stream[self.i - 1]

    def word(self):
        """The unquoted word at the cursor, or None."""
        item = self.peek()
        if isinstance(item, Segment) and self.k < len(item.words) and item.words[self.k].raw == item.words[self.k].value:
            return item.words[self.k].value
        return None

    def take_word(self, want, last=False):
        if self.word() != want:
            raise _Unparsed
        self.k += 1
        if last and self.k < len(self.stream[self.i].words):
            raise _Unparsed  # `fi x`, `done x`: bash reads no word after a closing one
        return want

    def newlines(self):
        while self.op() == "\n":
            self.i += 1

    def span(self, begin):
        return tuple(item for item in self.stream[begin:self.i + 1] if isinstance(item, Segment))

    def compound_list(self):
        items = []
        self.newlines()
        while True:
            item = self.peek()
            if item is None or (isinstance(item, Op) and item.op in _LIST_ENDS) or self.word() in _CLOSERS:
                return CommandList(items)
            node = self.and_or()
            if self.op() not in (";", "\n", "&"):
                items.append((node, ""))
                return CommandList(items)
            items.append((node, self.take_op(";", "\n", "&").op))
            self.newlines()

    def and_or(self):
        first, rest = self.pipeline(), []
        while self.op() in ("&&", "||"):
            op = self.take_op("&&", "||").op
            self.newlines()
            rest.append((op, self.pipeline()))
        return AndOr(first, rest)

    def pipeline(self):
        negated = False
        while self.word() in ("!", "time"):
            negated ^= self.word() == "!"
            if self.word() == "time":
                self.k += 1
                if self.word() == "-p":
                    self.k += 1
            else:
                self.k += 1
        commands = [self.command()]
        while self.op() in ("|", "|&"):
            self.i += 1
            self.newlines()
            commands.append(self.command())
        return Pipeline(commands, negated)

    def command(self):
        item, begin = self.peek(), self.i
        if item is None:
            raise _Unparsed
        if isinstance(item, Op):
            opened = self.take_op("(")
            nxt = self.peek()
            if isinstance(nxt, Op) and nxt.op == "(" and nxt.start == opened.start + 1:
                return self._through_close(begin, 1)  # `((`: an arithmetic command
            body = self.compound_list()
            self.take_op(")")
            after = self.peek()
            if isinstance(after, Segment) and not after.words and after.redirects:
                self.closers[after.start] = self.entry(begin)  # `( ... ) > f`: the group's own redirections
                self.i += 1
            return Group("subshell", body)
        word = self.word()
        if word == "{":
            self.k += 1
            body = self.compound_list()
            self.close("}", self.entry(begin))
            return Group("brace", body)
        if word == "if":
            return self._if(begin)
        if word in ("while", "until"):
            self.k += 1
            head = self.compound_list()
            self.take_word("do")
            body = self.compound_list()
            self.close("done", self.entry(begin))
            return Loop(word, head, body, self.span(begin))
        if word in ("for", "select"):
            return self._for(begin)
        if word == "case":
            return self._case(begin)
        if word == "function":
            self.k += 1
            name = self.word()
            if name is None:
                raise _Unparsed
            self.k += 1
            if self.op() == "(":
                self.take_op("(")
                self.take_op(")")
            return self._function_body(begin, name)
        if word == "[[":
            return self._condition(begin)
        if word in _CLOSERS:
            raise _Unparsed
        at = self.k
        self.i, self.k = self.i + 1, 0
        nxt = self.peek()
        if isinstance(nxt, Op) and nxt.op == "(":
            words = item.words[at:]
            if len(words) == 1 and self._followed_by(")"):
                self.take_op("(")
                self.take_op(")")
                return self._function_body(begin, words[0].value)
            if words and words[-1].raw.endswith("=") and nxt.start == words[-1].end:
                self.i += 1
                return self._through_close(begin, 1)  # `NAME=(...)`: an array assignment
            raise _Unparsed
        return Simple(item, at)

    def _followed_by(self, op):
        after = self.stream[self.i + 1] if self.i + 1 < len(self.stream) else None
        return isinstance(after, Op) and after.op == op

    def _through_close(self, begin, depth):
        """Consume to the `)` that closes `depth` open parentheses; the span is one Opaque command."""
        while depth:
            item = self.peek()
            if item is None:
                raise _Unparsed
            if isinstance(item, Op):
                depth += (item.op == "(") - (item.op == ")")
                self.i += 1
            else:
                self.i, self.k = self.i + 1, 0
        return Opaque(tuple(x for x in self.stream[begin:self.i] if isinstance(x, Segment)))

    def _condition(self, begin):
        while True:
            item = self.peek()
            if item is None:
                raise _Unparsed
            if isinstance(item, Op):
                self.i += 1
                continue
            closes = [j for j in range(self.k, len(item.words)) if item.words[j].raw == "]]"]
            self.i, self.k = self.i + 1, 0
            if closes:
                if closes[0] + 1 < len(item.words):
                    raise _Unparsed
                return Opaque(tuple(x for x in self.stream[begin:self.i] if isinstance(x, Segment)))

    def _if(self, begin):
        self.k += 1
        branches, orelse = [], None
        while True:
            condition = self.compound_list()
            self.take_word("then")
            branches.append((condition, self.compound_list()))
            if self.word() != "elif":
                break
            self.k += 1
        if self.word() == "else":
            self.k += 1
            orelse = self.compound_list()
        self.close("fi", self.entry(begin))
        return If(branches, orelse)

    def _for(self, begin):
        self.k += 1
        head = None
        if self.op() == "(":
            opened = self.take_op("(")
            nxt = self.peek()
            if not (isinstance(nxt, Op) and nxt.op == "(" and nxt.start == opened.start + 1):
                raise _Unparsed
            head = self._through_close(self.i - 1, 1)
        else:
            if self.word() is None:
                raise _Unparsed
            self.i, self.k = self.i + 1, 0  # the name, `in` and its words: the rest of this segment
        if self.op() in (";", "\n"):
            self.i += 1
        self.newlines()
        self.take_word("do")
        body = self.compound_list()
        self.close("done", self.entry(begin))
        return Loop("for", head, body, self.span(begin))

    def _case(self, begin):
        subject = self.stream[begin] if isinstance(self.stream[begin], Segment) else None
        self.k += 1
        if self.peek() is None or isinstance(self.peek(), Op):
            raise _Unparsed
        self.k += 1
        self.newlines()
        self.take_word("in")
        clauses = []
        while True:
            self.newlines()
            if self.word() == "esac":
                self.close("esac", self.entry(begin))
                return Case(subject, clauses)
            if self.op() == "(":
                self.i += 1
            while self.op() != ")":  # the patterns, `|` between them; a pattern's `)` closes no group
                item = self.peek()
                if item is None or (isinstance(item, Op) and item.op != "|"):
                    raise _Unparsed
                self.i, self.k = self.i + 1, 0
            self.i += 1
            body = self.compound_list()
            if self.op() in _CASE_ENDS:
                clauses.append((body, self.take_op(*_CASE_ENDS).op))
                continue
            clauses.append((body, ""))
            self.newlines()
            self.close("esac", self.entry(begin))
            return Case(subject, clauses)

    def _function_body(self, begin, name):
        self.newlines()
        body = self.command()
        return Function(name, body, self.span(begin))


def parse(command, kind=None):
    """Parsed(segments, tree, closers) of `command`: `lex`'s segments, the structure the shell gives them (the node
    types above) and each compound closer's entry (the module header), or tree None when the command does not parse
    here, so its reader knows nothing it structures."""
    pwsh = kind == "pwsh" or (kind is None and isinstance(command, PowerShellText))
    text = str(command or "")
    parsed = _remembered(("parse", text, pwsh), lambda: _parse(text, pwsh))
    return Parsed(list(parsed.segments), parsed.tree, parsed.closers)


def _parse(text, pwsh):
    lexer = _Lexer(text, pwsh)
    segments = lexer.run()
    parser = _Parser(lexer.stream)
    try:
        tree = parser.compound_list()
        if parser.peek() is not None:
            raise _Unparsed
    except (_Unparsed, RecursionError):
        tree = None
    return Parsed(segments, tree, dict(parser.closers) if tree is not None else {})


# The children of each node type, in source order. A new node type is added here or every reader skips its commands.
_CHILDREN = {
    CommandList: lambda node: [item for item, _terminator in node.items],
    AndOr: lambda node: [node.first] + [pipeline for _op, pipeline in node.rest],
    Pipeline: lambda node: node.commands,
    Group: lambda node: [node.body],
    If: lambda node: [part for branch in node.branches for part in branch]
                     + ([node.orelse] if node.orelse is not None else []),
    Loop: lambda node: ([node.head] if node.head is not None else []) + [node.body],
    Case: lambda node: [body for body, _terminator in node.clauses],
    Function: lambda node: [node.body],
    Simple: lambda node: [],
    Opaque: lambda node: [],
}
NODES = tuple(_CHILDREN)  # every node type `parse` builds


def nodes(node):
    """Every node of the parsed `node`, itself first, in source order."""
    yield node
    for child in _CHILDREN.get(type(node), lambda _node: [])(node):
        yield from nodes(child)


def simples(node):
    """Every `Simple` command of the parsed `node`, in source order."""
    return (each for each in nodes(node) if isinstance(each, Simple))


def may_split(word):
    """True when bash may turn the lexed `word` into several words: an unquoted expansion splits on IFS, and an
    unquoted brace makes one word per alternative."""
    return any(kind == "u" and re.search(r"[$`{]", text) for text, kind in word.parts)


# -- bodies a segment runs ----------------------------------------------------------------------------------------
_PS_COMMAND = re.compile(r"[-/]c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?", re.I)
_CMD_RUN = re.compile(r"/{1,2}[ck]", re.I)
_SHELL_C = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
_NOEXEC = frozenset(("bash", "sh", "zsh", "dash", "ksh"))  # `-n` reads the program and runs nothing


def bodies(segment):
    """(kind, text) of each body `segment` runs: kind 'sh', 'pwsh' or 'cmd'. Substitutions in its words and
    redirect targets, a heredoc a shell reads, the program a launcher word takes (`bash -c`, `su root -c`,
    `eval`, `watch`, `cmd /c`, `pwsh -Command`) wherever the launcher stands in the segment, and the code the segment's
    git call runs (`git_bodies`)."""
    out = [("sh", sub.body) for sub in segment.substitutions]
    out += [("pwsh" if hd.reader in POWERSHELLS else "sh", hd.body) for hd in segment.heredocs
            if hd.reader in _SHELL_WORDS]
    return out + launched_bodies(segment) + [("sh", body.text) for body in git_bodies(segment)]


def launched_bodies(segment):
    """(kind, text) of each program a launcher word of `segment` takes (`bodies`' last part): `bash -c`, `su root -c`,
    `eval`, `trap`, `watch`, `cmd /c`, `pwsh -Command`, wherever the launcher stands in the segment."""
    out = []
    values = [w.value for w in segment.words]
    for k, value in enumerate(values):
        name = base(value)
        rest = values[k + 1:]
        if name in SHELLS:
            at = next((j for j, a in enumerate(rest) if _SHELL_C.fullmatch(a)), None)
            noexec = name in _NOEXEC and any(re.fullmatch(r"-[A-Za-z]*n[A-Za-z]*", a) for a in rest[:(at or 0) + 1])
            if at is not None and at + 1 < len(rest) and not noexec:
                out.append(("sh", rest[at + 1]))
        elif name == "eval" and rest:
            out.append(("sh", " ".join(rest)))
        elif name == "trap" and rest:
            action = rest[1:] if rest[0] == "--" else rest
            # The action is shell code the shell runs at exit or on a signal; `-l`, `-p`, `-` and an empty action
            # run nothing.
            if len(action) > 1 and action[0] and action[0][:1] != "-":
                out.append(("sh", action[0]))
        elif name == "watch":
            j = 0
            while j < len(rest) and rest[j].startswith("-"):
                j += 2 if rest[j] in ("-n", "--interval", "-q", "--equexit") else 1
            if j < len(rest):
                out.append(("sh", " ".join(rest[j:])))
        elif name == "cmd":
            at = next((j for j, a in enumerate(rest) if _CMD_RUN.fullmatch(a)), None)
            if at is not None and at + 1 < len(rest):
                out.append(("cmd", " ".join(rest[at + 1:])))
        elif name in POWERSHELLS:
            at = next((j for j, a in enumerate(rest) if _PS_COMMAND.fullmatch(a)), None)
            if at is not None and at + 1 < len(rest):
                out.append(("pwsh", " ".join(rest[at + 1:])))
    return out


def git_bodies(segment):
    """The `_git_options.Body` of each piece of shell code a git call of `segment` runs from its words, as written
    (`_git_options.code`: a code option's value, the words after `bisect run` or `submodule foreach`, a `-c` value of
    a key that names a command, the value of a `NAME=value` word before git that names one, the command an `ext::` URL
    names), where git is the program the segment runs: its program word past reserved words, `NAME=value` and the
    wrappers (`command_parts` through `PROGRAM_WRAPPERS`). A `git` another program takes as an argument (`echo git ...`)
    is data. A word the shell expands is read as its text, which the walk reads as code it cannot hold."""
    from _git_options import code
    values = [w.value for w in segment.words]
    at, _chdirs, edits = command_parts(values, through=PROGRAM_WRAPPERS)
    if at >= len(values) or base(values[at]) != "git":
        return []
    env = dict(values[edit[1]].partition("=")[::2] for edit in edits if edit[0] == "set" and edit[1] is not None)
    return code(values[at + 1:], env).bodies


def walk(command, kind=None, depth=0):
    """(kind, text, segments, depth) for `command` (depth 0) and, depth first, every body its segments run
    (`bodies`). The top kind is "pwsh" for a `PowerShellText` command, else "sh"."""
    kind = kind or ("pwsh" if isinstance(command, PowerShellText) else "sh")
    segments = lex(command, kind)
    yield kind, command, segments, depth
    if depth >= _MAX_DEPTH:
        return
    for segment in segments:
        for body_kind, body in bodies(segment):
            yield from walk(body, body_kind, depth + 1)


# -- what a Python program launches -------------------------------------------------------------------------------
_PYTHON_LAUNCHERS = {"subprocess": frozenset(("run", "Popen", "call", "check_call", "check_output", "getoutput",
                                              "getstatusoutput")),
                     "os": frozenset(("system", "popen"))}


PythonLaunch = namedtuple("PythonLaunch", "command cwd env")


def python_commands(program):
    """The shell command of each process `program` (Python source) starts (`python_launches`)."""
    return [launch.command for launch in python_launches(program)]


def python_launches(program):
    """`PythonLaunch(command, cwd, env)` for each process `program` (Python source) starts through `subprocess` or
    `os.system` / `os.popen`, in `ast.walk` order. `command` is a literal command string or argv list, or a name the
    program binds once to one. `cwd` is the launch's directory option: "" where it passes none, its literal value, and
    None where its value is no literal, or the program calls `os.chdir` and the value is not absolute (the launch's
    directory is then unread). `env` is True where the launch passes an `env=` other than `None` or `os.environ`: an
    environment the program builds. A computed command,
    `os.exec*`/`os.spawn*` and `asyncio` are unread. A string handed to anything else is data, and so is all of a
    program that does not parse. Parsing prints nothing: a warning the program's own text raises (an invalid escape)
    would reach the agent on the hook's stderr. Inside a `_git_commit.memoized` block (one payload) a program is parsed
    once, whichever reader asks, so the result is a tuple no reader changes."""
    memo = sys.modules.get("_git_commit")
    if memo is None or not hasattr(memo, "cached"):
        return _python_launches(program)
    return memo.cached(("python_launches", program), lambda: _python_launches(program))


def _python_launches(program):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(program)
    except (SyntaxError, ValueError):
        return ()
    modules, functions, stores, assigned, chdirs, environs = {}, set(), Counter(), {}, set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update((alias.asname or alias.name, alias.name) for alias in node.names
                           if alias.name in _PYTHON_LAUNCHERS)
        elif isinstance(node, ast.ImportFrom) and node.module in _PYTHON_LAUNCHERS:
            functions.update(alias.asname or alias.name for alias in node.names
                             if alias.name in _PYTHON_LAUNCHERS[node.module])
            if node.module == "os":
                chdirs.update(alias.asname or alias.name for alias in node.names if alias.name == "chdir")
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            environs.update(alias.asname or alias.name for alias in node.names if alias.name == "environ")
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            stores[node.id] += 1
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            assigned[node.targets[0].id] = node.value

    def literal(node, seen=()):
        if isinstance(node, ast.Name):
            if node.id in seen or stores[node.id] != 1 or node.id not in assigned:
                return None
            return literal(assigned[node.id], seen + (node.id,))
        if isinstance(node, (ast.List, ast.Tuple)):
            return [literal(item, seen) for item in node.elts]
        try:
            return ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError):
            return None

    def launchers(owner):
        """The launch functions of the module `owner` names: an imported name or `__import__("os")`."""
        if isinstance(owner, ast.Name):
            return _PYTHON_LAUNCHERS.get(modules.get(owner.id), ())
        if isinstance(owner, ast.Call) and isinstance(owner.func, ast.Name) and owner.func.id == "__import__" \
                and owner.args and isinstance(owner.args[0], ast.Constant):
            return _PYTHON_LAUNCHERS.get(owner.args[0].value, ())
        return ()

    def moves(call):
        """True for `os.chdir(...)`: every later launch's directory is the one it names."""
        return (isinstance(call, ast.Name) and call.id in chdirs) or (
            isinstance(call, ast.Attribute) and call.attr == "chdir" and isinstance(call.value, ast.Name)
            and modules.get(call.value.id) == "os")

    def inherits(env):
        """True for an `env=` that hands the launch the program's own environment: `None` or `os.environ`."""
        return (isinstance(env, ast.Constant) and env.value is None) or (
            isinstance(env, ast.Attribute) and env.attr == "environ" and isinstance(env.value, ast.Name)
            and modules.get(env.value.id) == "os") or (isinstance(env, ast.Name) and env.id in environs)

    moved = any(isinstance(node, ast.Call) and moves(node.func) for node in ast.walk(tree))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        call = node.func
        direct = isinstance(call, ast.Name) and call.id in functions
        if not (direct or (isinstance(call, ast.Attribute) and call.attr in launchers(call.value))):
            continue
        arg = node.args[0] if node.args else next((key.value for key in node.keywords if key.arg == "args"), None)
        value = literal(arg) if arg is not None else None
        if isinstance(value, list) and all(isinstance(word, str) for word in value):
            value = shlex.join(value)
        if not isinstance(value, str):
            continue
        keywords = {key.arg: key.value for key in node.keywords if key.arg}
        cwd = "" if "cwd" not in keywords else literal(keywords["cwd"])
        if cwd is not None and not isinstance(cwd, str):
            cwd = None
        if moved and not (cwd and (os.path.isabs(cwd) or cwd.startswith("/"))):
            cwd = None  # read from the directory `os.chdir` moved to, which the walk does not hold
        found.append(PythonLaunch(value, cwd, "env" in keywords and not inherits(keywords["env"])))
    return tuple(found)


# -- option readers -----------------------------------------------------------------------------------------------
def options(args, short_values="", long=(), long_values=(), aliases=None, short_optional=""):
    """Options(flags, exact, values, operands, where, operand_at) of a GNU/git-style argument list.

    `flags` holds each short letter present and each long name a typed `--prefix` can mean (every candidate when it is
    ambiguous, so a check for a dangerous option fails closed); `exact` holds the long names spelled in full, for a
    check whose option makes the call safe. A short letter in `short_values` takes the rest of its bundle or the next
    word, one in `short_optional` only the rest of its bundle; a long name in `long_values` takes `=value` or the next
    word. `aliases` maps a long name to the short letter it spells, so both land on one key. `values` maps each key
    to its values in order; a value the list ends before reads as "". `where` maps each key to the index in `args` of
    the word each value comes from, parallel to `values`: the next word, or the option's own word for an attached or
    `=` value (None for a missing or empty one); `operand_at` is the index of each operand. Options after operands
    count until `--`. Every other letter is a flag."""
    aliases = aliases or {}
    flags, exact, values, where, operands, operand_at = set(), set(), {}, {}, [], []
    names = tuple(long) + tuple(long_values)
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            operands.extend(args[i:])
            operand_at.extend(range(i, len(args)))
            break
        if a.startswith("--"):
            typed, eq, value = a[2:].partition("=")
            hits = [typed] if typed in names else [n for n in names if n.startswith(typed)] if typed else []
            if not hits and typed.startswith("no-"):
                continue
            hits = hits or [typed]
            takes = all(h in long_values for h in hits)
            at = i - 1 if value else None
            if takes and not eq and i < len(args):
                value, at, i = args[i], i, i + 1
            for h in hits:
                key = aliases.get(h, h)
                flags.update((h, key))
                if typed == h:
                    exact.add(h)
                if eq or takes:
                    values.setdefault(key, []).append(value)
                    where.setdefault(key, []).append(at)
            continue
        if a.startswith("-") and len(a) > 1:
            for k, letter in enumerate(a[1:], 1):
                flags.add(letter)
                if letter in short_values or letter in short_optional:
                    value = a[k + 1:]
                    at = i - 1 if value else None
                    if not value and letter in short_values and i < len(args):
                        value, at, i = args[i], i, i + 1
                    values.setdefault(letter, []).append(value)
                    where.setdefault(letter, []).append(at)
                    break
            continue
        operands.append(a)
        operand_at.append(i - 1)
    return Options(flags, exact, values, operands, where, operand_at)


def ps_param(word, name, minimum=1):
    """True when `word` is PowerShell parameter `name` (lowercase, no dash) spelled by any prefix of at least
    `minimum` letters, `-Name:value` included."""
    if not word[:1] in ("-", "–") or len(word) < 2:
        return False
    typed = word[1:].split(":", 1)[0].lower()
    return len(typed) >= minimum and name.startswith(typed)


def rule_matches(body, text, flags=0):
    """True when the allow rule whose parenthesised text is `body` matches the subcommand `text` the way the client
    does: `:*` is a trailing ` *`, `*` is any text, and a trailing ` *` also matches the bare command. The one reader
    of that shape: the guard's consent route and the proof of the shipped allow rows both call it."""
    if body.endswith(":*"):
        body = body[:-2] + " *"
    pattern = ".*".join(map(re.escape, body.split("*")))
    if body.endswith(" *") and body.count("*") == 1:
        pattern = re.escape(body[:-2]) + "(?: .*)?"
    return re.fullmatch(pattern, text, flags | re.S) is not None


def cmd_switches(args, dash=False):
    """The switches of a cmd.exe argument list, lowercase: `/S`, `//S` (Git Bash), `/F/S/Q`, `/A:H`, and `-S` when the
    tool takes `-` too (`dash`). A switch is one letter, with an optional `:value`; a word of longer pieces is a
    path (`/tmp/sub`), never a run of switches."""
    out = set()
    for a in args:
        if a[:1] == "/" and len(a) > 1:
            pieces = [p for p in a.lstrip("/").split("/") if p]
            if pieces and all(len(p) == 1 or p[1] == ":" for p in pieces):
                out.update(p.lower() for p in pieces)
        elif dash and a[:1] == "-" and len(a) > 1 and not a.startswith("--"):
            out.add(a[1:].lower())
    return out


# -- command position -----------------------------------------------------------------------------------------------
_ENV_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Reserved words that open a command position: the next word is the program the segment runs.
_RESERVED = frozenset({"!", "{", "}", "if", "then", "do", "else", "elif", "while", "until"})
# Prefix commands that execute their operand: name -> (value-taking options, positionals before it).
_WRAPPERS = {
    "command": (frozenset(), 0),
    "env": (frozenset({"-u", "-C", "--unset", "--chdir"}), 0),
    "exec": (frozenset({"-a"}), 0),
    "nice": (frozenset({"-n", "--adjustment"}), 0),
    "nohup": (frozenset(), 0),
    "stdbuf": (frozenset({"-i", "-o", "-e"}), 0),
    "time": (frozenset({"-f", "-o"}), 0),
    "timeout": (frozenset({"-k", "-s", "--kill-after", "--signal"}), 1),
}
# Wrappers that also run their operand but change its user or session; a caller that must prove a repository's
# state passes them in `through` only when it does not need to.
OPAQUE_WRAPPERS = {
    "sudo": (frozenset({"-u", "-g", "-h", "-p", "-C", "-D", "--user", "--group", "--host", "--prompt", "--chdir"}), 0),
    "doas": (frozenset({"-u", "-C"}), 0),
    "builtin": (frozenset(), 0),
    "setsid": (frozenset(), 0),
}
# Wrapper options that change the directory their wrapped program runs in, by wrapper name.
_CHDIR_OPTIONS = {"env": ("-C", "--chdir"), "sudo": ("-D", "--chdir")}


# xargs options that take the next word; the optional-value ones (`-i`, `-l`, `-e`) take only an attached value.
XARGS_VALUES = frozenset(("-I", "-L", "-n", "-P", "-a", "-d", "-E", "-s", "--arg-file", "--delimiter", "--max-args",
                          "--max-procs", "--max-chars", "--process-slot-var"))
# The wrappers a reader of the program a command runs steps through besides `_WRAPPERS` (`command_parts` `through`):
# `sudo` and `xargs` run their operand with the environment edits written before it, so the program's environment and
# the program word are read past them as one reading.
PROGRAM_WRAPPERS = ("sudo", "xargs")


def _env_options(tokens, index, chdirs, edits):
    """The index past `env`'s options from `tokens[index]` (GNU env: short options cluster, `-u`/`-C` take the rest of
    their word or the next one, a lone `-` is `-i`, `--` ends them), appending each `-C`/`--chdir` directory to
    `chdirs` and each environment edit to `edits` as `command_parts` describes them."""
    while index < len(tokens):
        token = tokens[index]
        if token == "-":
            edits.append(("clear",))
        elif token == "--":
            return index + 1
        elif not token.startswith("-"):
            return index
        elif token.startswith("--"):
            long_name, sep, _value = token.partition("=")
            if long_name == "--ignore-environment":
                edits.append(("clear",))
            elif long_name in ("--unset", "--chdir"):
                if sep:
                    where = (index, len(long_name) + 1)
                else:
                    index += 1
                    where = (index, 0) if index < len(tokens) else (None, 0)
                (edits.append(("unset",) + where) if long_name == "--unset" else chdirs.append(where))
        else:
            for at in range(1, len(token)):
                letter = token[at]
                if letter == "i":
                    edits.append(("clear",))
                elif letter in "uC":
                    if at + 1 < len(token):
                        where = (index, at + 1)
                    else:
                        index += 1
                        where = (index, 0) if index < len(tokens) else (None, 0)
                    (edits.append(("unset",) + where) if letter == "u" else chdirs.append(where))
                    break
        index += 1
    return index


def command_parts(tokens, through=()):
    """(program index, directory options, environment edits) for `tokens`: where the program word sits after reserved
    words, `NAME=value` and wrapper prefixes (`nohup`, `timeout 600`, `env -u X FOO=1`, and the `OPAQUE_WRAPPERS` named
    in `through`); each directory-changing wrapper option before it in order as `(index, prefix)`: the token at `index`
    holds the directory text from `prefix` on (`--chdir=DIR`, `-CDIR`, otherwise the whole word), or index None when
    the option has no value word (`env -C`, `env --chdir`, and, with `sudo` in `through`, `sudo -D` and `sudo
    --chdir`); and each change the shell's prefix and `env` make to the program's environment, in order: `("set",
    index)` for the `NAME=value` token there, `("unset", index, prefix)` for the name `env -u`/`--unset` gives from
    `prefix` on (index None when it has no word), and `("clear",)` for `env -i`, `--ignore-environment` or `-`. A
    wrapper option's value is never an edit. `xargs` in `through` is read with its options (`XARGS_VALUES`)."""
    index, chdirs, edits = 0, [], []
    while index < len(tokens) and (tokens[index] in _RESERVED or _ENV_ASSIGNMENT.match(tokens[index])):
        if tokens[index] not in _RESERVED:
            edits.append(("set", index))
        index += 1
    while index < len(tokens):
        name = base(tokens[index])
        spec = _WRAPPERS.get(name) or (OPAQUE_WRAPPERS.get(name) if name in through else None) or (
            (XARGS_VALUES, 0) if name == "xargs" and name in through else None)
        if spec is None:
            return index, chdirs, edits
        value_options, positionals = spec
        index += 1
        if name == "env":
            index = _env_options(tokens, index, chdirs, edits)
            while index < len(tokens) and _ENV_ASSIGNMENT.match(tokens[index]):
                edits.append(("set", index))
                index += 1
            continue
        while index < len(tokens) and tokens[index].startswith("-") and tokens[index] != "-":
            token = tokens[index]
            options = _CHDIR_OPTIONS.get(name, ())
            if token in value_options:
                if token in options:
                    chdirs.append((index + 1, 0) if index + 1 < len(tokens) else (None, 0))
                index += 2
            else:
                long_name, sep, _rest = token.partition("=")
                if sep and token.startswith("--") and long_name in options:
                    chdirs.append((index, len(long_name) + 1))
                elif token[:2] in options and len(token) > 2 and not token.startswith("--"):
                    chdirs.append((index, 2))
                index += 1
        index += positionals
        # bash's `time` is a reserved word, so the command after it takes a prefix; `sudo` sets `NAME=value` operands
        while name in ("time", "sudo") and index < len(tokens) and _ENV_ASSIGNMENT.match(tokens[index]):
            edits.append(("set", index))
            index += 1
    return index, chdirs, edits


def command_prefix(tokens, through=()):
    """(program index, directory options) of `command_parts`."""
    return command_parts(tokens, through)[:2]


def command_index(tokens, through=()):
    """Index of the program `tokens` runs after reserved words, `NAME=value` and wrapper prefixes (`nohup`,
    `timeout 600`, `env -u X FOO=1`, and the `OPAQUE_WRAPPERS` named in `through`)."""
    return command_prefix(tokens, through)[0]


def executable_index(segment):
    """(tokens, index of the program they run); `segment` is a token list."""
    return segment, command_index(segment)


def _shell_operand(tokens, index):
    """(index of the operand after a `bash`/`sh` word's options, whether `-c` makes it a command string, whether the
    shell starts with allexport on: `-a`, `-o allexport`, the last of them and `+a`/`+o allexport` winning)."""
    index += 1
    command_string = allexport = False
    while index < len(tokens) and tokens[index][:1] in ("-", "+"):
        option = tokens[index]
        index += 1
        if option == "--":
            break
        if option.startswith("--"):
            if option in ("--rcfile", "--init-file"):
                index += 1
            continue
        letters = option[1:]
        if option[0] == "-" and "n" in letters:
            return len(tokens), False, False
        command_string |= option[0] == "-" and "c" in letters
        for letter in letters:
            if letter == "a":
                allexport = option[0] == "-"
            elif letter in "oO":
                if letter == "o" and index < len(tokens) and tokens[index] == "allexport":
                    allexport = option[0] == "-"
                index += 1
    return index, command_string, allexport


# `allexport`: the shell the body runs in starts with allexport on (`bash -a -c`), so each assignment exports.
LauncherBody = namedtuple("LauncherBody", "body start end scoped allexport", defaults=(False,))


def literal_launcher_body(tokens, index):
    """Literal eval/bash/sh command body and its argv slice. A shell scopes cwd/env; eval does not.
    `None` means no executable body, including `bash -n`. Callers own body recursion and state."""
    if index >= len(tokens):
        return None
    head = base(tokens[index])
    if head == "eval":
        return LauncherBody(" ".join(tokens[index + 1:]), index + 1, len(tokens), False)
    if head not in ("bash", "sh"):
        return None
    operand, command_string, allexport = _shell_operand(tokens, index)
    if command_string and operand < len(tokens):
        return LauncherBody(tokens[operand], operand, operand + 1, True, allexport)
    return None


# -- views other modules read ---------------------------------------------------------------------------------------
def executable_text(command):
    """`command` without the heredoc bodies the shell hands to a program as stdin: a body is data, and its free text
    must not reach a content matcher."""
    command = str(command or "")
    out, cursor = [], 0
    for start, end in sorted((hd.start, hd.end) for seg in lex(command) for hd in seg.heredocs):
        out.append(command[cursor:max(start, cursor)])
        cursor = max(end, cursor)
    out.append(command[cursor:])
    return "".join(out)


def executable_spans(command):
    """(start, end, text) of each top-level segment; offsets name the original command."""
    command = str(command or "")
    for seg in lex(command):
        yield seg.start, seg.end, command[seg.start:seg.end]


def command_words(segment):
    """([Word], insertion offset) for a simple literal command, else None. New arguments go before the first
    redirect or comment. Substitutions and heredocs need shell evaluation, so a rewriter leaves those forms alone."""
    segments = lex(segment)
    if len(segments) != 1:
        return None if segments else ([], len(segment.rstrip()))
    seg = segments[0]
    if seg.substitutions or seg.heredocs or re.search(r"\$\(|`|<<", re.sub(r"'[^']*'", "", segment)):
        return None
    out = list(seg.words)
    insert = min([r.start for r in seg.redirects] + [len(segment.rstrip())])
    comment = re.search(r"(?:^|(?<=\s))#", segment[seg.end:])
    if comment and not seg.redirects:
        insert = seg.end + comment.start()
    return out, insert


def executable_word(words, segment):
    """The first word after syntactic assignment prefixes, never an assignment's quoted value."""
    return next((i for i, word in enumerate(words)
                 if not _ENV_ASSIGNMENT.match(segment[word.start:word.end])), len(words))


def shell_code(command):
    """`command` with each heredoc body, and each quoted `-c`/`-e`/`-p` program, blanked unless a shell reads it:
    a program another interpreter runs is data to a shell matcher. Offsets of the rest are kept."""
    command = str(command or "")
    blanks = []
    for seg in lex(command):
        blanks += [(hd.start, hd.end) for hd in seg.heredocs if hd.reader not in _SHELL_WORDS]
        ws = seg.words
        for k in range(1, len(ws) - 1):
            if ws[k].value in ("-c", "-e", "-p") and ws[k + 1].raw[:1] in ("'", '"'):
                prog = next((w.value for w in reversed(ws[:k]) if not w.value.startswith("-")), "")
                if base(prog) not in _SHELL_WORDS:
                    blanks.append((ws[k + 1].start + 1, ws[k + 1].end - 1))
    out, cursor = [], 0
    for start, end in sorted(blanks):
        if start < cursor or end < start:
            continue
        out.append(command[cursor:start])
        out.append(re.sub(r"[^\n]", " ", command[start:end]))
        cursor = end
    out.append(command[cursor:])
    return "".join(out)


PYTHON_PROGRAM = r"python(?:3(?:\.\d+)?)?|py"  # the program names `is_python` accepts, as pattern text for a command-line regex
_PYTHON = re.compile(PYTHON_PROGRAM)


def is_python(word):
    """True when a program word runs a Python interpreter: `python`, `python3`, `python3.12` or `py`, under any
    directory and with or without `.exe`."""
    return bool(_PYTHON.fullmatch(base(word)))
