"""PreToolUse member of pre_edit_dispatch: an Edit that deletes the tail of a line keeps the line's break.

The client's Edit, given an empty new_string, also deletes the line break right after old_string
when old_string does not end in one. That suits deleting a whole line; a span that starts mid-line
instead joins its line to the next (two bullets merge, a code line swallows the one below it).
When old_string occurs once, starts mid-line and has a line break right after it, this rewrites
the call to replace old_string plus that break with the break alone, which the client applies as
written. Every other call passes untouched, a non-unique old_string included, since the client
refuses that call. Process class: it corrects input and never denies.

Retire it when the live Edit keeps the break for an empty new_string: with this member removed, delete
" Tail." from a scratch file holding "a. Tail.\\nb\\n" and read the file back; "a.\\nb\\n" retires it.
"""


def _text(path):
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8-sig").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError, TypeError):
        return None


def process(payload):
    if payload.get("tool_name") != "Edit":
        return None
    tool_input = payload.get("tool_input") or {}
    old, new = tool_input.get("old_string"), tool_input.get("new_string")
    if new != "" or not isinstance(old, str) or not old or old.endswith("\n") or tool_input.get("replace_all"):
        return None
    text = _text(tool_input.get("file_path"))
    if text is None or text.count(old) != 1:
        return None
    at = text.find(old)
    if at <= 0 or text[at - 1] == "\n" or not text.startswith("\n", at + len(old)):
        return None
    return {"updatedInput": dict(tool_input, old_string=old + "\n", new_string="\n")}
