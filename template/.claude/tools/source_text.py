#!/usr/bin/env python3
"""Text scanning shared by tools: blank comment text, the line-comment rule, and template splitting.

`mask_comments` blanks comment text to spaces (columns kept), keeping strings whole; `has_line_comments` says
whether a file's language has `//` comments; `template_parts` splits a template body on its `${...}` holes.
"""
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
    """True when `path`'s language has `//` line comments; `.css` has block comments only."""
    return not path.endswith(".css")
