#!/usr/bin/env python3
"""git's options as data: the one home of git's global options and of each subcommand's option table.

`_shell_lex.options` is the one reader of an option table (bundles, unique prefixes, values, `--`); this module holds
what it reads for git, and the one reader of the global options before the subcommand (`leading`), so the floor's
command parser (`_git_commit`), the write grammar (`_shell_writes`), the guard's subcommand walks
(`dangerous_shell_guard`) and the replay's read targeting (`tools/floor_replay.py`) agree on where a git call's
subcommand starts and which words are option values. Stdlib only, and no hook module imports: `floor_replay` loads
this file by path.

`GIT_OPTIONS[sub]` is the positional tail of `_shell_lex.options` for `git <sub>`: (short letters taking a value, long
names, long names taking a value, aliases, short letters taking an attached value). A table lists the options a
reader asks about and the names a typed prefix could mean for them; an option it does not list is read as a flag. A
subcommand with no row (`merge`, `stash`, `submodule`) is read with `NO_OPTIONS`: only its exact long names and
operands.
`RISKY[sub]` names the flag keys (a short letter, or a long name) that make a listed subcommand write a named file or
run a program, so `options(...).flags` meeting one means the call may write any path: an ambiguous prefix counts, and
every key must be one its table can produce. So must each key of `WORKTREE_OPTIONS` and of the `git config` flag sets
below, which the grammar matches against a parsed call.
"""
from collections import namedtuple

# git(1): the global options that take a value, as `git.c` reads them (the next word, or `=value` for a long name).
GLOBAL_VALUE = frozenset(("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--attr-source",
                          "--config-env"))
# The global options that take none and run nothing. Any other word starting with `-` ahead of the subcommand
# (`--exec-path`, `--list-cmds`, `--html-path`) is read as one that takes none and is not known to run nothing.
GLOBAL_FLAG = frozenset(("-p", "-P", "--paginate", "--no-pager", "--bare", "--no-replace-objects",
                         "--literal-pathspecs", "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs",
                         "--no-optional-locks", "--no-advice", "--no-lazy-fetch", "--version", "--help"))

# One global option: `name` as git spells it (None for an unread word), `value` (None for a flag or a missing value),
# `at` its index in the words, and `takes` True when the value is the next word (so `at + 1` holds it).
Global = namedtuple("Global", "name value at takes")


def leading(args):
    """(globals, at): the `Global` options at the start of git's `args` (the words after `git`), and the index of the
    subcommand, the first word that is no option (len(args) when none). git matches a global option by its exact name;
    `--git-dir=x` and `--git-dir x` read alike, and a value option with no value word ends the words. A None word
    (one the shell did not hold) is an option of unknown name."""
    found, i = [], 0
    while i < len(args):
        arg = args[i]
        if arg is None:
            found.append(Global(None, None, i, False))
        elif not arg.startswith("-"):
            break
        elif arg in GLOBAL_VALUE:
            if i + 1 < len(args):
                found.append(Global(arg, args[i + 1], i, True))
                i += 1
            else:
                found.append(Global(arg, None, i, False))
        elif arg.startswith("--") and "=" in arg and arg.partition("=")[0] in GLOBAL_VALUE:
            name, _, value = arg.partition("=")
            found.append(Global(name, value, i, False))
        else:
            found.append(Global(arg.partition("=")[0] if arg.startswith("--") else arg, None, i, False))
        i += 1
    return found, min(i, len(args))


_FETCH_LONG = ("all", "multiple", "append", "atomic", "force", "keep", "prefetch", "prune", "prune-tags", "tags",
               "no-tags", "recurse-submodules", "no-recurse-submodules", "dry-run", "write-fetch-head",
               "no-write-fetch-head", "quiet", "verbose", "progress", "update-head-ok", "unshallow", "update-shallow",
               "ipv4", "ipv6", "show-forced-updates", "no-show-forced-updates", "auto-maintenance", "auto-gc",
               "set-upstream", "porcelain", "stdin")
_FETCH_VALUES = ("depth", "deepen", "shallow-since", "shallow-exclude", "refmap", "upload-pack", "exec", "jobs",
                 "server-option", "negotiation-tip", "negotiation-restrict", "negotiation-include", "filter",
                 "recurse-submodules-default", "submodule-prefix")
# The diff family's `--output=<file>` writes a file; its other options are read as flags.
_DIFF = ("", (), ("output",))

# `git commit`, `merge`, `cherry-pick` and `revert` publish a commit: the rows below read the words of each, so a value
# (`-m <msg>`, `--cleanup <mode>`, `--mainline <n>`) is never the ref a reader looks for. A `-S[<keyid>]` or
# `--gpg-sign[=<keyid>]` value is attached only.
_COMMIT_LONG = ("all", "amend", "branch", "dry-run", "edit", "no-edit", "gpg-sign", "no-gpg-sign", "include",
                "interactive", "long", "no-post-rewrite", "post-rewrite", "no-status", "status", "no-verify", "verify",
                "null", "only", "patch", "pathspec-file-nul", "porcelain", "quiet", "reset-author", "short",
                "signoff", "no-signoff", "untracked-files", "verbose", "allow-empty", "allow-empty-message")
_MERGE_LONG = ("commit", "no-commit", "edit", "no-edit", "ff", "no-ff", "ff-only", "squash", "no-squash", "log",
               "no-log", "signoff", "no-signoff", "stat", "no-stat", "summary", "no-summary", "compact-summary",
               "verify", "no-verify", "verify-signatures", "no-verify-signatures", "autostash", "no-autostash",
               "allow-unrelated-histories", "rerere-autoupdate", "no-rerere-autoupdate", "overwrite-ignore",
               "no-overwrite-ignore", "progress", "no-progress", "quiet", "verbose", "gpg-sign", "no-gpg-sign",
               "abort", "quit", "continue")
# The sequencer's own flags, which cherry-pick and revert share (`-s` is `--signoff` there, never a strategy).
_PICK_LONG = ("edit", "no-edit", "no-commit", "signoff", "gpg-sign", "no-gpg-sign", "rerere-autoupdate",
              "no-rerere-autoupdate", "continue", "skip", "abort", "quit", "mainline", "cleanup", "strategy",
              "strategy-option")
_PICK_VALUES = ("mainline", "cleanup", "strategy", "strategy-option")
_PICK_ALIASES = {"mainline": "m", "strategy-option": "X", "edit": "e", "no-commit": "n", "signoff": "s",
                 "gpg-sign": "S"}

NO_OPTIONS = ("", (), ())
GIT_OPTIONS = {
    "commit": ("cCFmt", _COMMIT_LONG,
               ("author", "cleanup", "date", "file", "fixup", "message", "reedit-message", "reuse-message", "squash",
                "template", "trailer", "pathspec-from-file"),
               {"all": "a", "reuse-message": "C", "reedit-message": "c", "edit": "e", "file": "F", "include": "i",
                "message": "m", "no-verify": "n", "only": "o", "patch": "p", "quiet": "q", "signoff": "s",
                "gpg-sign": "S", "template": "t", "untracked-files": "u", "verbose": "v", "null": "z"}, "Su"),
    "merge": ("mFsX", _MERGE_LONG, ("message", "file", "strategy", "strategy-option", "cleanup", "into-name"),
              {"message": "m", "file": "F", "strategy": "s", "strategy-option": "X", "edit": "e",
               "verbose": "v", "quiet": "q", "gpg-sign": "S"}, "S"),
    "cherry-pick": ("mX", _PICK_LONG + ("ff", "allow-empty", "allow-empty-message", "keep-redundant-commits", "empty"),
                    _PICK_VALUES + ("empty",), _PICK_ALIASES, "S"),
    "revert": ("mX", _PICK_LONG + ("reference",), _PICK_VALUES, _PICK_ALIASES, "S"),
    "branch": ("u",
               ("delete", "force", "quiet", "remotes", "all", "list", "move", "copy", "verbose", "track", "no-track",
                "set-upstream-to", "unset-upstream", "edit-description", "contains", "no-contains", "merged",
                "no-merged", "points-at", "sort", "format", "color", "column", "abbrev", "ignore-case", "omit-empty",
                "create-reflog", "recurse-submodules", "show-current"),
               ("set-upstream-to", "points-at", "sort", "format")),
    "reset": ("",
              ("hard", "soft", "mixed", "merge", "keep", "quiet", "patch", "intent-to-add", "recurse-submodules",
               "pathspec-from-file", "pathspec-file-nul", "refresh", "no-refresh"), ("pathspec-from-file",)),
    "clean": ("e", ("dry-run", "force", "interactive", "quiet", "exclude"), ("exclude",)),
    "push": ("o",
             ("all", "branches", "mirror", "delete", "tags", "follow-tags", "dry-run", "porcelain", "force",
              "force-with-lease", "force-if-includes", "repo", "set-upstream", "thin", "no-thin", "quiet", "verbose",
              "progress", "recurse-submodules", "verify", "no-verify", "signed", "atomic", "push-option", "ipv4",
              "ipv6", "receive-pack", "exec", "prune"),
             ("repo", "receive-pack", "exec", "push-option", "recurse-submodules")),
    "checkout": ("bB",
                 ("quiet", "progress", "force", "ours", "theirs", "track", "no-track", "guess", "detach", "orphan",
                  "ignore-skip-worktree-bits", "merge", "conflict", "patch", "ignore-other-worktrees",
                  "overwrite-ignore", "recurse-submodules", "overlay", "no-overlay", "pathspec-from-file",
                  "pathspec-file-nul"), ("orphan", "conflict", "pathspec-from-file")),
    "restore": ("s",
                ("source", "staged", "worktree", "ours", "theirs", "merge", "conflict", "ignore-unmerged", "overlay",
                 "no-overlay", "quiet", "progress", "patch", "pathspec-from-file", "pathspec-file-nul",
                 "recurse-submodules", "ignore-skip-worktree-bits"), ("source", "pathspec-from-file")),
    "switch": ("cC",
               ("create", "force-create", "detach", "guess", "no-guess", "force", "discard-changes", "merge",
                "conflict", "orphan", "track", "no-track", "quiet", "progress", "recurse-submodules",
                "ignore-other-worktrees"), ("create", "force-create", "conflict", "orphan")),
    "update-ref": ("m", ("no-deref", "stdin", "create-reflog"), ()),
    "symbolic-ref": ("m", ("delete", "quiet", "short", "recurse", "no-recurse"), ()),
    "fetch": ("jo", _FETCH_LONG, _FETCH_VALUES),
    # `pull` takes `--jobs`, unlike `fetch`, and `-S` with an attached value only.
    "pull": ("osX",
             _FETCH_LONG + ("rebase", "no-rebase", "ff", "no-ff", "ff-only", "commit", "no-commit", "edit", "no-edit",
                            "squash", "no-squash", "stat", "no-stat", "log", "no-log", "signoff", "verify",
                            "no-verify", "autostash", "no-autostash", "allow-unrelated-histories", "gpg-sign",
                            "verify-signatures", "jobs"),
             tuple(name for name in _FETCH_VALUES if name != "jobs") + ("strategy", "strategy-option", "cleanup"),
             None, "jS"),
    "tag": ("umF",
            ("list", "delete", "verify", "annotate", "sign", "force", "edit", "create-reflog", "ignore-case",
             "omit-empty", "column", "no-column", "color"),
            ("message", "file", "local-user", "cleanup", "trailer", "sort", "format", "contains", "no-contains",
             "merged", "no-merged", "points-at"),
            {"list": "l", "delete": "d", "verify": "v", "annotate": "a", "sign": "s", "force": "f", "edit": "e",
             "message": "m", "file": "F", "local-user": "u", "ignore-case": "i"}, "n"),
    "gc": ("", ("prune", "no-prune", "aggressive", "auto", "quiet", "force", "keep-largest-pack", "cruft",
                "max-cruft-size", "expire-to", "detach"), ()),
    # The work-tree writers `_shell_writes._git_some` proves in an index-only or report-only form, and the
    # subcommands that write a named file or run a program (`RISKY`).
    "rm": ("", ("cached", "force", "dry-run", "quiet", "ignore-unmatch", "sparse", "pathspec-file-nul"),
           ("pathspec-from-file",)),
    "mv": ("", ("force", "dry-run", "verbose", "sparse"), ()),
    "apply": ("pC",
              ("stat", "numstat", "summary", "check", "index", "cached", "intent-to-add", "3way", "apply", "no-add",
               "binary", "reverse", "reject", "unidiff-zero", "inaccurate-eof", "recount", "verbose", "quiet",
               "allow-overlap", "unsafe-paths", "ignore-space-change", "ignore-whitespace",
               "allow-binary-replacement"),
              ("build-fake-ancestor", "exclude", "include", "whitespace", "directory")),
    "rebase": ("xsX",
               ("quit", "continue", "abort", "skip", "interactive", "autosquash", "autostash", "force", "root",
                "keep-base", "signoff", "edit-todo", "show-current-patch", "apply", "merge", "rebase-merges",
                "update-refs", "no-verify", "verify", "quiet", "verbose", "stat", "no-stat"),
               ("exec", "strategy", "strategy-option", "onto", "empty", "whitespace", "gpg-sign"),
               {"exec": "x", "strategy": "s", "strategy-option": "X"}),
    "grep": ("efABCm", ("open-files-in-pager", "only-matching", "count", "files-with-matches", "files-without-match",
                        "no-index", "untracked", "cached", "recurse-submodules", "quiet"), ("max-depth", "threads"),
             None, "O"),
    "ls-remote": ("", ("quiet", "tags", "heads", "refs", "get-url", "symref"), ("upload-pack", "exec", "sort")),
    "archive": ("o", ("list", "verbose"), ("output", "remote", "exec", "format", "prefix", "add-file"),
                {"output": "o"}),
    "config": ("f",
               ("replace-all", "add", "get", "get-all", "get-regexp", "get-urlmatch", "global", "system", "local",
                "worktree", "unset", "unset-all", "rename-section", "remove-section", "list", "edit", "get-color",
                "get-colorbool", "name-only", "show-origin", "show-scope", "includes", "no-includes", "fixed-value",
                "bool", "int", "bool-or-int", "bool-or-str", "path", "expiry-date", "null"),
               ("file", "blob", "type", "default", "comment", "value"),
               {"file": "f", "list": "l", "edit": "e", "null": "z"}),
    "init": ("b", ("quiet", "bare", "shared"), ("separate-git-dir", "template", "initial-branch", "object-format")),
    "read-tree": ("", ("reset", "merge", "update", "empty", "quiet", "verbose"),
                  ("index-output", "prefix", "exclude-per-directory")),
    **{sub: _DIFF for sub in ("diff", "log", "show", "whatchanged", "range-diff", "diff-tree", "diff-files",
                              "diff-index")},
}

# The flag keys that make a listed subcommand write a named file or run a program: an output file, a pager, an upload,
# receive or archive program, a config file or its editor, a separate git directory, an exec line.
RISKY = {
    **{sub: ("output",) for sub in ("diff", "log", "show", "whatchanged", "range-diff", "diff-tree", "diff-files",
                                    "diff-index")},
    "grep": ("O", "open-files-in-pager"), "fetch": ("upload-pack", "exec"), "ls-remote": ("upload-pack", "exec"),
    "push": ("receive-pack", "exec"), "pull": ("upload-pack",), "archive": ("o", "output", "remote", "exec"),
    "config": ("f", "e", "file", "edit"), "branch": ("edit-description",), "init": ("separate-git-dir",),
    "rebase": ("x", "exec"), "read-tree": ("index-output",), "apply": ("build-fake-ancestor",),
}

# The flag keys that void an index-only or report-only form of a work-tree writer (`_shell_writes._git_some`): any option
# a typed prefix could mean for them (`options` reads every candidate of an ambiguous prefix) writes the work tree.
WORKTREE_OPTIONS = {"apply": ("index", "apply", "reject"), "restore": ("W", "worktree"),
                    "reset": ("hard", "merge", "keep", "recurse-submodules")}

# `git config`'s grammar (git-config(1)) over the option keys `options` reads (a long name, or its short letter): the
# options that make it write and the options that make it read.
CONFIG_WRITE_FLAGS = ("unset", "unset-all", "add", "replace-all", "rename-section", "remove-section", "e", "edit")
CONFIG_READ_FLAGS = ("get", "get-all", "get-regexp", "get-urlmatch", "l", "list", "get-color", "get-colorbool")
