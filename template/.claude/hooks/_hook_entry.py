"""One reading of a settings hook entry, in both forms the client accepts: shell (`command`, run by a shell) and
exec (`command` plus `args`, run directly, `${CLAUDE_PROJECT_DIR}` filled inside each argument).

`line(hook)` is the entry's one-line text, the same for both forms of one registration, so a name such as a
`$disable.hooks` target matches either. `argv(hook, project_dir)` is what to start. A reader that looks at
`hook["command"]` alone sees only the program name of an exec entry. Proof: tests/test_hook_entry.py.
"""
import os
import re
import shlex

_PROJECT_VAR = re.compile(r"\$\{CLAUDE_PROJECT_DIR\}|\$CLAUDE_PROJECT_DIR\b")


def line(hook):
    """A shell entry's `command` as written; an exec entry as the shell entry that would start the same words."""
    command = str(hook.get("command") or "")
    args = hook.get("args")
    if not isinstance(args, list):
        return command
    words = [command]
    for arg in map(str, args):
        arg = arg.replace("${CLAUDE_PROJECT_DIR}", "$CLAUDE_PROJECT_DIR")
        words.append('"%s"' % arg if not arg or "$" in arg or any(c.isspace() for c in arg) else arg)
    return " ".join(words)


def argv(hook, project_dir=None):
    """The words the entry starts, the project folder filled in (`project_dir`, else CLAUDE_PROJECT_DIR; with neither
    the variable stays). A shell entry is split into words, so a pipe or `||` in one is not honoured."""
    project_dir = project_dir or os.environ.get("CLAUDE_PROJECT_DIR")
    args = hook.get("args")
    if isinstance(args, list):
        words = [str(hook.get("command") or "")] + [str(a) for a in args]
    else:
        words = shlex.split(str(hook.get("command") or ""))
    if not project_dir:
        return words
    folder = str(project_dir).replace("\\", "/")
    return [_PROJECT_VAR.sub(lambda _: folder, word) for word in words]
