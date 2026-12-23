"""The floor's one shell lexer (T1). Every floor module reads a shell command through it:

    lex(command)               -> [Segment]  each simple command: words, redirects, heredocs, substitutions, the
                                             operator that ends it, its source span
    walk(command)              -> (kind, text, [Segment], depth) for the command and every body it runs: `$(...)`,
                                  backticks, `<(...)`, `bash -c`, `eval`, `watch`, `cmd /c`, `pwsh -Command`, and a
                                  heredoc fed to a shell
    options(args, ...)         -> Options  GNU/git option parsing: bundled and split short flags, a value in the
                                  bundle or the next word, unique long prefixes, `--name=value`, options after
                                  operands, `--`
    ps_param(word, name)       -> bool  a PowerShell parameter spelled by any prefix, `-Name:value` included

No grammar: no reader needs which loop, branch or pipeline a command sits in.

A word's `value` is what the shell passes (quotes removed, escapes applied; a substitution stays as its source text,
so a reader sees it is not literal), `text` keeps backslashes (a Windows path) and `raw` is the source. Quoted text is
one word, so `grep "rm -rf"` holds no `rm` word while `"rm" -rf` does. A heredoc body is data unless a shell reads
it; its `$(...)` still runs when the delimiter is unquoted. PowerShell text (a `PowerShellText` command, or a body
`walk` reads as `pwsh`) adds its here-strings: `@'...'@` and `@"..."@` are one word, recorded as a heredoc whose
reader is the shell or `Invoke-Expression` that runs it (none: data); a `$(...)` in `@"..."@` runs. An unterminated quote is a literal character, so a malformed
command still splits at every separator and can only over-block. Stdlib only.
"""
import os
import re
from collections import namedtuple

Word = namedtuple("Word", "value text raw start end")
Redirect = namedtuple("Redirect", "op target start end")
Heredoc = namedtuple("Heredoc", "delimiter quoted body start end reader")
Substitution = namedtuple("Substitution", "body start end")
Segment = namedtuple("Segment", "words redirects heredocs substitutions start end op")
Options = namedtuple("Options", "flags values operands")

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
            subs.append(Substitution(s[start:end], start, end))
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
        start, value, text = i, [], []
        while i < n:
            c = s[i]
            if c in "<>" and s.startswith("(", i + 1):
                end = self._paren_end(i + 2)
                subs.append(Substitution(s[i + 2:end], i + 2, end))
                value.append(s[i:end + 1])
                text.append(s[i:end + 1])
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
                    i += 1
                elif s[i + opener - 1] == "'":
                    i = self._ansi(i + 2, value, text) if opener == 2 else self._literal(i + 1, value, text)
                else:
                    i = self._dquote(i + opener, value, text, subs)
                continue
            if s.startswith("$(", i) or c == "`":
                i = self._substitution(i, value, text, subs)
                continue
            if s.startswith("${", i):
                end = self._brace(i, subs)
                value.append(s[i:end + 1])
                text.append(s[i:end + 1])
                i = end + 1
                continue
            value.append(c)
            text.append(c)
            i += 1
        i = min(i, n)
        return Word("".join(value), "".join(text), s[start:i], start, i), i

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

    def _dquote(self, i, value, text, subs):
        """A double-quoted span: an escaped `$`, backtick, quote or backslash is literal."""
        s, n = self.s, self.n
        while i < n and s[i] != '"':
            c = s[i]
            if c == "\\" and i + 1 < n:
                nxt = s[i + 1]
                if nxt in '$`"\\\n':
                    value.append("" if nxt == "\n" else nxt)
                else:
                    value.append(s[i:i + 2])
                text.append(s[i:i + 2])
                i += 2
            elif s.startswith("$(", i) or c == "`":
                i = self._substitution(i, value, text, subs)
            elif s.startswith("${", i):
                end = self._brace(i, subs)
                value.append(s[i:end + 1])
                text.append(s[i:end + 1])
                i = end + 1
            else:
                value.append(c)
                text.append(c)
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
                self._close(segments, cur, "\n")
                cur = self._fresh()
                i = self._heredoc_bodies(i + 1, pending)
            elif c in "<>" and not s.startswith("(", i + 1) or s.startswith("&>", i):
                i = self._redirect(i, i, cur, pending)
            else:
                op = next((o for o in _OPERATORS if s.startswith(o, i)), None)
                if op:
                    self._close(segments, cur, op)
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
        self._close(segments, cur, "")
        if pending:
            self._heredoc_bodies(n, pending)
        if self.here:
            self._here_readers(segments)
        return self._frozen(segments)

    def _frozen(self, segments):
        """`segments` with each list frozen to a tuple: the memo hands every reader the same segments, so an edit to
        one is an error rather than the next reader's surprise."""
        segments[:] = [segment._replace(words=tuple(segment.words), redirects=tuple(segment.redirects),
                                        heredocs=tuple(segment.heredocs),
                                        substitutions=tuple(segment.substitutions)) for segment in segments]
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
        word = Word(body, body, s[i:end], i, end)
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

    def _close(self, segments, cur, op):
        if cur["words"] or cur["redirects"]:
            segments.append(Segment(cur["words"], cur["redirects"], cur["heredocs"], cur["subs"],
                                    cur["start"], cur["end"], op))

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


# -- bodies a segment runs ----------------------------------------------------------------------------------------
_PS_COMMAND = re.compile(r"[-/]c(?:o(?:m(?:m(?:a(?:n(?:d)?)?)?)?)?)?", re.I)
_CMD_RUN = re.compile(r"/{1,2}[ck]", re.I)
_SHELL_C = re.compile(r"-[A-Za-z]*c[A-Za-z]*")
_NOEXEC = frozenset(("bash", "sh", "zsh", "dash", "ksh"))  # `-n` reads the program and runs nothing


def bodies(segment):
    """(kind, text) of each body `segment` runs: kind 'sh', 'pwsh' or 'cmd'. Substitutions in its words and
    redirect targets, a heredoc a shell reads, the program a launcher word takes (`bash -c`, `su root -c`,
    `eval`, `watch`, `cmd /c`, `pwsh -Command`) wherever the launcher stands in the segment."""
    out = [("sh", sub.body) for sub in segment.substitutions]
    out += [("pwsh" if hd.reader in POWERSHELLS else "sh", hd.body) for hd in segment.heredocs
            if hd.reader in _SHELL_WORDS]
    return out + launched_bodies(segment)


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


# -- option readers -----------------------------------------------------------------------------------------------
def options(args, short_values="", long=(), long_values=(), aliases=None, short_optional=""):
    """Options(flags, values, operands) of a GNU/git-style argument list.

    `flags` holds each short letter present and each long name a typed `--prefix` can mean (every candidate when it is
    ambiguous, so a check for a dangerous option fails closed). A short letter in `short_values` takes the rest of its bundle or the next
    word, one in `short_optional` only the rest of its bundle; a long name in `long_values` takes `=value` or the next
    word. `aliases` maps a long name to the short letter it spells, so both land on one key. `values` maps each key
    to its values in order; a value the list ends before reads as "". Options after operands count until `--`. Every other letter is a flag."""
    aliases = aliases or {}
    flags, values, operands = set(), {}, []
    names = tuple(long) + tuple(long_values)
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            operands.extend(args[i:])
            break
        if a.startswith("--"):
            typed, eq, value = a[2:].partition("=")
            hits = [typed] if typed in names else [n for n in names if n.startswith(typed)] if typed else []
            if not hits and typed.startswith("no-"):
                continue
            hits = hits or [typed]
            takes = all(h in long_values for h in hits)
            if takes and not eq and i < len(args):
                value, i = args[i], i + 1
            for h in hits:
                key = aliases.get(h, h)
                flags.update((h, key))
                if eq or takes:
                    values.setdefault(key, []).append(value)
            continue
        if a.startswith("-") and len(a) > 1:
            for k, letter in enumerate(a[1:], 1):
                flags.add(letter)
                if letter in short_values or letter in short_optional:
                    value = a[k + 1:]
                    if not value and letter in short_values and i < len(args):
                        value, i = args[i], i + 1
                    values.setdefault(letter, []).append(value)
                    break
            continue
        operands.append(a)
    return Options(flags, values, operands)


def ps_param(word, name, minimum=1):
    """True when `word` is PowerShell parameter `name` (lowercase, no dash) spelled by any prefix of at least
    `minimum` letters, `-Name:value` included."""
    if not word[:1] in ("-", "–") or len(word) < 2:
        return False
    typed = word[1:].split(":", 1)[0].lower()
    return len(typed) >= minimum and name.startswith(typed)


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
# xargs options that take the next word; the optional-value ones (`-i`, `-l`, `-e`) take only an attached value.
XARGS_VALUES = frozenset(("-I", "-L", "-n", "-P", "-a", "-d", "-E", "-s", "--arg-file", "--delimiter", "--max-args",
                          "--max-procs", "--max-chars", "--process-slot-var"))


def _env_options(tokens, index):
    """The index past `env`'s options from `tokens[index]` (GNU env: short options cluster, `-u`/`-C` take the rest of
    their word or the next one, `--` ends them)."""
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            return index + 1
        if not token.startswith("-"):
            return index
        if token in ("--unset", "--chdir"):
            index += 1
        elif not token.startswith("--"):
            at = next((at for at in range(1, len(token)) if token[at] in "uC"), None)
            if at == len(token) - 1:
                index += 1
        index += 1
    return index


def command_index(tokens, through=()):
    """Index of the program `tokens` runs after reserved words, `NAME=value` and wrapper prefixes (`nohup`,
    `timeout 600`, `env -u X FOO=1`, and the `OPAQUE_WRAPPERS` named in `through`). `xargs` in `through` is read with
    its options (`XARGS_VALUES`)."""
    index = 0
    while index < len(tokens) and (tokens[index] in _RESERVED or _ENV_ASSIGNMENT.match(tokens[index])):
        index += 1
    while index < len(tokens):
        name = base(tokens[index])
        spec = _WRAPPERS.get(name) or (OPAQUE_WRAPPERS.get(name) if name in through else None) or (
            (XARGS_VALUES, 0) if name == "xargs" and name in through else None)
        if spec is None:
            return index
        value_options, positionals = spec
        index += 1
        if name == "env":
            index = _env_options(tokens, index)
            while index < len(tokens) and _ENV_ASSIGNMENT.match(tokens[index]):
                index += 1
            continue
        while index < len(tokens) and tokens[index].startswith("-") and tokens[index] != "-":
            index += 2 if tokens[index] in value_options else 1
        index += positionals
        # bash's `time` is a reserved word, so the command after it takes a prefix or a `{` group; `sudo` sets
        # `NAME=value` operands
        while name in ("time", "sudo") and index < len(tokens) and (
                _ENV_ASSIGNMENT.match(tokens[index]) or (name, tokens[index]) == ("time", "{")):
            index += 1
    return index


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


PYTHON_PROGRAM = r"python(?:3(?:\.\d+)?)?|py"  # the program names `is_python` accepts, as pattern text for a command-line regex
_PYTHON = re.compile(PYTHON_PROGRAM)


def is_python(word):
    """True when a program word runs a Python interpreter: `python`, `python3`, `python3.12` or `py`, under any
    directory and with or without `.exe`."""
    return bool(_PYTHON.fullmatch(base(word)))


_PYTHON_VALUE_OPTIONS = frozenset({"-X", "-W", "-Q"})


def runs_script(command, script, *, flag=None):
    """True when a segment of `command`, or of any body it holds, executes `script` (`script_runs`), with `flag` among
    its words when given: a long flag also counts in its `--flag=value` form."""
    return any(not flag or has_flag(words, flag) for words in script_runs(command, script))


def script_runs(command, script):
    """The words of each segment of `command`, or of any body it holds (`walk`: `bash -c`, `eval`, a substitution, a
    script it writes and runs), that executes `script` (a basename), directly or as python's script, behind any wrapper
    word (`env`, `time`, `nohup`, `sudo`), from the program word on. A mention (a path argument, quoted data, a heredoc
    body) is not a run."""
    found = []
    for _kind, _text, segments, _depth in walk(command):
        for segment in segments:
            tokens = [word.value for word in segment.words]
            words = tokens[command_index(tokens, tuple(OPAQUE_WRAPPERS)):]
            if not words:
                continue
            target = _python_script(words[1:]) if is_python(words[0]) else words[0]
            if target and target.replace("\\", "/").rsplit("/", 1)[-1] == script:
                found.append(words)
    return found


def has_flag(words, flag):
    """True when `flag` is one of `words`; a long flag also counts in its `--flag=value` form."""
    return flag in words or (flag.startswith("--") and any(word.startswith(flag + "=") for word in words))


def _python_script(args):
    """The script python runs from its arguments: the first word past its options. None for `-c`/`-m`, which run
    no script file."""
    skip = False
    for word in args:
        if skip:
            skip = False
        elif word in ("-c", "-m"):
            return None
        elif word in _PYTHON_VALUE_OPTIONS:
            skip = True
        elif not word.startswith("-") or word == "-":
            return word
    return None
