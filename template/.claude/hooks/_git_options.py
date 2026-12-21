#!/usr/bin/env python3
"""git's options as data: the one home of git's global options and of each subcommand's option table.

`_shell_lex.options` is the one reader of an option table (bundles, unique prefixes, values, `--`); this module holds
what it reads for git, and the one reader of the global options before the subcommand (`leading`), so the floor's
command parser (`_git_commit`), the write grammar (`_shell_writes`), the guard's subcommand walks
(`dangerous_shell_guard`) and the replay's read targeting (`tools/floor_replay.py`) agree on where a git call's
subcommand starts and which words are option values. Stdlib only, and no hook module imports at load: `floor_replay`
loads this file by path (`form` imports `_shell_lex` when it first reads a call).

`GIT_OPTIONS[sub]` is the positional tail of `_shell_lex.options` for `git <sub>`: (short letters taking a value, long
names, long names taking a value, aliases, short letters taking an attached value). A table lists the options a
reader asks about and the names a typed prefix could mean for them; an option it does not list is read as a flag. A
subcommand with no row (`add`, `stash`, `submodule`) is read with `NO_OPTIONS`: only its exact long names and
operands.
`WRITES[sub]` and `form(sub, rest)` are the one owner of what a git call writes: `WRITES` the places a subcommand may
write in its widest form, and `form` the places the call's own form writes (a list, dry-run or index-only form writes
less) and each file it writes, placed by the word that names it (`File`), with what its words do not name (`Form.extra`).
Each consumer reads what it guards from `form` and keeps no list of its own: the floor's same-call rules
(`_commit_scope.writes_git_state`, `writes_index`), the write grammar (`_shell_writes._git_writes`), the sidecar guard
(`GUARDED` places and each file) and the wait guard (a call that writes nothing is a short read). A subcommand no row
holds, but for `hash-object` (`_git_objects.SUBCOMMAND`, which writes an object and only with `-w`), and a command whose
effect no kind bounds (`OPAQUE`), writes every place and anywhere.
`RISKY[sub]` names the flag keys (a short letter, or a long name) that make a listed subcommand write a named file or
run a program, so `options(...).flags` meeting one means the call may write any path: an ambiguous prefix counts, and
every key must be one its table can produce. `FILE_OPTIONS[sub]` are the `RISKY` keys that only write the file their
value names, which `form` places. So must each key of `WORKTREE_OPTIONS` and of the `git config` flag sets below, which
the reader matches against a parsed call.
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


# What a git subcommand may write, in its widest form; `form` reads the form a call takes (a list, dry-run or index-only
# form of one writes less). A place is one of KINDS: `tree` the work tree's files, `index`, `refs` the local branches,
# tags, HEAD, stash and notes, `remotes` the remote-tracking refs and the remotes (fetch, push, a remote's
# configuration), `config` the repository's settings and worktree list, `objects` the object database alone, `files` a
# file outside the git directory that is no checkout file (a patch, a bundle, a new work tree). A read subcommand
# writes none. A name no row holds writes every place (`hash-object` aside, which `writes` reads as the object writer it
# is): a name git does not know (a typo, an alias, an extension) or a command `git help -a` lists that no row reads
# (`gitk`, `scalar`, `instaweb`). So does a command whose effect no kind bounds (`OPAQUE`).
KINDS = frozenset(("tree", "index", "refs", "remotes", "config", "objects", "files"))


def _row(kinds, *subs):
    return {sub: frozenset(kinds.split()) for sub in subs}


def _object_writer():
    """The subcommand that writes an object from a file or a stream, as the one seam that runs it names it
    (`_git_objects.SUBCOMMAND`; no other file spells it). Read when a call is first asked about, never at load: the
    seam imports `_git_run`, which a replay of another tree must load for itself."""
    import os
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    from _git_objects import SUBCOMMAND
    return SUBCOMMAND


# A command that runs a program, a server or a GUI, or reads and writes whatever its input names: no kind bounds it.
OPAQUE = ("difftool", "mergetool", "hook", "for-each-repo", "send-email", "http-backend", "daemon", "gui", "gui.tcl",
          "citool", "update", "remote-ext", "remote-fd", "remote-ftp", "remote-ftps", "remote-http", "remote-https", "interpret-trailers",
          "mailsplit", "mailinfo", "imap-send")

WRITES = {
    **_row("", "status", "log", "show", "diff", "rev-parse", "ls-files", "ls-tree", "cat-file", "rev-list", "describe",
           "shortlog", "blame", "grep", "for-each-ref", "show-ref", "merge-base", "name-rev", "check-ignore",
           "check-attr", "check-ref-format", "var", "version", "help", "ls-remote", "count-objects", "cherry",
           "range-diff", "diff-tree", "diff-files", "diff-index", "whatchanged", "show-branch", "verify-commit",
           "verify-tag", "fsck", "archive", "patch-id", "annotate", "pickaxe", "check-mailmap", "column", "diff-pairs",
           "fmt-merge-msg", "fsck-objects", "get-tar-commit-id", "last-modified", "pack-redundant", "repo",
           "request-pull", "show-index", "stripspace", "survey", "verify-pack", "fast-export", "upload-pack",
           "upload-archive", "ls-tree"),
    **_row("files", "format-patch", "init", "init-db", "bugreport", "diagnose", "unpack-file", "credential-store",
           "credential-wincred", "credential-cache", "credential"),
    **_row("tree", "clean"),
    **_row("tree index", "rm", "mv", "restore", "apply", "read-tree", "merge-index", "merge-one-file", "merge-ours",
           "merge-recursive", "merge-recursive-ours", "merge-recursive-theirs", "merge-resolve", "merge-octopus",
           "merge-subtree", "rerere"),
    **_row("tree index refs", "checkout", "switch", "reset", "stash", "merge", "rebase", "cherry-pick", "revert", "am",
           "history", "subtree", "quiltimport"),
    **_row("tree index refs remotes", "pull"),
    **_row("tree index config", "sparse-checkout"),  # set, init, reapply and disable rewrite skip-worktree bits
    **_row("tree config", "submodule"),  # `submodule add` also stages the path; its other forms leave the index
    **_row("tree refs", "bisect"),
    **_row("index", "add", "stage", "update-index"),
    **_row("index refs", "commit"),
    **_row("refs config", "branch"),
    **_row("refs", "tag", "update-ref", "symbolic-ref", "notes", "reflog", "pack-refs", "replay", "receive-pack"),
    **_row("remotes", "fetch", "push", "fetch-pack", "send-pack", "http-push"),
    **_row("remotes config", "remote"),
    **_row("config", "config"),
    **_row("config files", "worktree"),
    **_row("objects", "gc", "prune", "repack", "write-tree", "commit-tree", "mktree", "merge-tree",
           "commit-graph", "unpack-objects", "mktag", "prune-packed", "backfill", "multi-pack-index", "http-fetch",
           "update-server-info", "mktag"),
    **_row("objects files", "bundle", "pack-objects", "index-pack"),
    **_row("objects config files", "clone"),
    **_row("objects remotes config files", "maintenance"),
    **_row("refs objects", "fast-import"),
    **_row("refs", "refs", "replace"),
    **_row("tree", "merge-file", "checkout-index"),
    **_row("tree index refs", "filter-branch"),
    **{sub: KINDS for sub in OPAQUE},
}


def writes(sub):
    """The places `git <sub>` may write (`WRITES`): the object database for the object writer
    (`_git_objects.SUBCOMMAND`), and every place for any other subcommand the table does not list, so a consumer that
    guards a place guards an unknown subcommand too."""
    if sub in WRITES:
        return WRITES[sub]
    return frozenset(("objects",)) if sub == _object_writer() else KINDS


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
# git-filter-branch(1)'s options whose value is a command it runs.
_FILTERS = ("setup", "env-filter", "tree-filter", "index-filter", "parent-filter", "msg-filter", "commit-filter",
            "tag-name-filter")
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
               ("set-upstream-to", "points-at", "sort", "format", "contains", "no-contains", "merged", "no-merged")),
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
                 "recurse-submodules", "ignore-skip-worktree-bits"), ("source", "pathspec-from-file", "conflict")),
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
    "gc": ("", ("prune", "no-prune", "aggressive", "auto", "quiet", "force", "keep-largest-pack", "cruft", "detach"),
           ("max-cruft-size", "expire-to")),
    # The work-tree writers `form` proves in an index-only or report-only form, and the subcommands that write a named
    # file or run a program (`RISKY`).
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
                "update-refs", "no-verify", "verify", "quiet", "verbose", "stat", "no-stat", "gpg-sign"),
               ("exec", "strategy", "strategy-option", "onto", "empty", "whitespace"),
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
    "clone": ("obucj",
              ("bare", "mirror", "no-checkout", "local", "no-hardlinks", "shared", "dissociate", "quiet", "verbose",
               "progress", "single-branch", "no-single-branch", "tags", "no-tags", "recurse-submodules", "shallow-submodules",
               "no-shallow-submodules", "remote-submodules", "no-remote-submodules", "sparse", "reject-shallow",
               "also-filter-submodules"),
              ("branch", "origin", "config", "jobs", "upload-pack", "template", "reference", "reference-if-able",
               "separate-git-dir", "depth", "shallow-since", "shallow-exclude", "filter", "server-option", "bundle-uri",
               "ref-format", "revision"),
              {"branch": "b", "origin": "o", "config": "c", "jobs": "j", "upload-pack": "u"}),
    "format-patch": ("ov",
                     ("stdout", "cover-letter", "numbered", "no-numbered", "signoff", "quiet", "no-stat", "binary",
                      "no-binary", "root", "progress", "attach", "inline", "thread", "no-thread", "keep-subject",
                      "no-attach", "no-signature", "rfc", "zero-commit", "ignore-if-in-upstream", "always", "no-notes",
                      "minimal", "patience", "histogram", "no-renames", "full-index"),
                     ("output-directory", "start-number", "reroll-count", "subject-prefix", "to", "cc", "in-reply-to",
                      "base", "signature", "signature-file", "filename-max-length", "add-header", "from", "range-diff",
                      "creation-factor", "interdiff", "cover-from-description"),
                     {"output-directory": "o", "reroll-count": "v", "keep-subject": "k", "numbered": "n",
                      "no-numbered": "N"}, "M"),
    "pack-objects": ("",
                     ("stdout", "revs", "all", "thin", "local", "incremental", "non-empty", "progress", "all-progress",
                      "quiet", "delta-base-offset", "keep-true-parents", "honor-pack-keep", "no-reuse-delta",
                      "no-reuse-object", "sparse", "shallow", "keep-unreachable", "pack-loose-unreachable", "cruft",
                      "no-cruft", "unpacked", "reflog", "indexed-objects", "stdin-packs", "include-tag", "use-bitmap-index",
                      "unpack-unreachable", "cruft-expiration", "write-bitmap-index", "path-walk"),
                     ("window", "depth", "threads", "compression", "max-pack-size", "index-version", "filter", "missing",
                      "window-memory", "name-hash-version", "uri")),
    "index-pack": ("o", ("stdin", "fix-thin", "verify", "strict", "no-rev-index", "rev-index", "promisor",
                         "fsck-objects", "check-self-contained-and-connected", "keep"),
                   ("index-version", "threads", "object-format", "max-input-size", "keep-msg")),
    "fast-export": ("", ("all", "no-data", "use-done-feature", "anonymize", "reference-excluded-parents",
                         "full-tree", "show-original-ids", "mark-tags"),
                    ("export-marks", "import-marks", "import-marks-if-exists", "signed-tags", "tag-of-filtered-object",
                     "anonymize-map", "refspec", "progress", "reencode")),
    "read-tree": ("", ("reset", "merge", "update", "empty", "quiet", "verbose"),
                  ("index-output", "prefix", "exclude-per-directory")),
    **{sub: _DIFF for sub in ("diff", "log", "show", "whatchanged", "range-diff", "diff-tree", "diff-files",
                              "diff-index")},
    # The subcommands whose options run code (`CODE_OPTIONS`) and that no row above reads.
    "difftool": ("xt", ("extcmd", "tool", "tool-help", "no-prompt", "prompt", "dir-diff", "symlinks", "gui",
                        "trust-exit-code"), ("extcmd", "tool"),
                 {"extcmd": "x", "tool": "t", "no-prompt": "y", "dir-diff": "d", "gui": "g"}),
    "filter-branch": ("d", ("force", "prune-empty"), _FILTERS + ("subdirectory-filter", "original", "state-branch"),
                      {"force": "f"}),
    "send-email": ("", (), ("to-cmd", "cc-cmd", "header-cmd", "sendmail-cmd", "smtp-server")),
    "daemon": ("", (), ("access-hook",)),
    "fetch-pack": ("", (), ("upload-pack", "exec")),
    "send-pack": ("", (), ("receive-pack", "exec")),
    "for-each-repo": ("", ("keep-going",), ("config",)),
}

# Where git runs a body (`Body.place`): at the top of the call's work tree, inside it below the top, away in a
# directory the call does not fix, or here, in the directory the call itself runs in (a clone's `ext::` command).
TOP, INSIDE, AWAY, HERE = "top", "inside", "away", "here"
# The option keys whose value is a command line git runs (`code` reads each as a body), and where git runs it
# (`Body.place`): at the top of the work tree (git-rebase(1) `--exec`, git-difftool(1) `--extcmd`, git-grep(1)
# `--open-files-in-pager`, git-send-email(1)'s commands), inside it (git-filter-branch(1)'s filters, in
# `<top>/.git-rewrite/t`, or away under its `-d` directory) or away (a transport's `--upload-pack`/`--receive-pack`/
# `--exec` in the remote repository, git-daemon(1) `--access-hook`).
CODE_OPTIONS = {
    "rebase": (("x", "exec"), TOP), "difftool": (("x", "extcmd"), TOP), "grep": (("O", "open-files-in-pager"), TOP),
    "send-email": (("to-cmd", "cc-cmd", "header-cmd", "sendmail-cmd", "smtp-server"), TOP),
    "filter-branch": (_FILTERS, INSIDE), "fetch": (("upload-pack", "exec"), AWAY), "pull": (("upload-pack",), AWAY),
    "ls-remote": (("upload-pack", "exec"), AWAY), "clone": (("u", "upload-pack"), AWAY),
    "push": (("receive-pack", "exec"), AWAY), "archive": (("exec",), AWAY),
    "fetch-pack": (("upload-pack", "exec"), AWAY), "send-pack": (("receive-pack", "exec"), AWAY),
    "daemon": (("access-hook",), AWAY),
}

# The flag keys that make a listed subcommand write a named file or run a program: an output file, a remote archive, a
# config file or its editor, a separate git directory, a template (its hooks), a clone's configuration, and every code
# option (`CODE_OPTIONS`).
_DIFFS = ("diff", "log", "show", "whatchanged", "range-diff", "diff-tree", "diff-files", "diff-index")
_WRITES_OR_RUNS = {
    **{sub: ("output",) for sub in _DIFFS},
    "archive": ("o", "output", "remote"), "config": ("f", "e", "file", "edit"), "branch": ("edit-description",),
    "init": ("separate-git-dir",), "read-tree": ("index-output",), "apply": ("build-fake-ancestor",),
    "clone": ("c", "config", "template", "separate-git-dir"), "index-pack": ("o",), "format-patch": ("o",),
    "fast-export": ("export-marks",),
}
RISKY = {sub: _WRITES_OR_RUNS.get(sub, ()) + CODE_OPTIONS.get(sub, ((), TOP))[0]
         for sub in (*_WRITES_OR_RUNS, *CODE_OPTIONS)}

# The `RISKY` keys that only create or truncate the file (or directory, `DIRECTORY_OPTIONS`) their value names and run
# nothing: `form` places each, and an unread word of a call whose every risky key is one of these is at most that file,
# which removes and moves no path.
FILE_OPTIONS = {
    **{sub: RISKY[sub] for sub in _DIFFS},
    "archive": ("o", "output"), "config": ("f", "file"), "read-tree": ("index-output",),
    "apply": ("build-fake-ancestor",), "index-pack": ("o",), "format-patch": ("o",), "fast-export": ("export-marks",),
}
DIRECTORY_OPTIONS = {"format-patch": ("o",)}

# The flag keys that void an index-only or report-only form of a work-tree writer (`form`): any option
# a typed prefix could mean for them (`options` reads every candidate of an ambiguous prefix) writes the work tree.
WORKTREE_OPTIONS = {"apply": ("index", "apply", "reject"), "restore": ("W", "worktree"),
                    "reset": ("hard", "merge", "keep", "recurse-submodules")}

# `git config`'s grammar (git-config(1)) over the option keys `options` reads (a long name, or its short letter): the
# options that make it write and the options that make it read.
CONFIG_WRITE_FLAGS = ("unset", "unset-all", "add", "replace-all", "rename-section", "remove-section", "e", "edit")
CONFIG_READ_FLAGS = ("get", "get-all", "get-regexp", "get-urlmatch", "l", "list", "get-color", "get-colorbool")


# -- the form a call takes ---------------------------------------------------------------------------------------------
# The first word that keeps a subcommand in its list or show form; no word at all lists too, except for a bare
# `git stash`, which is `git stash push`.
LISTS = {"stash": ("list", "show"), "worktree": ("list",), "notes": ("list", "show"),
         "submodule": ("status", "summary"), "sparse-checkout": ("list", "check-rules"),
         "remote": ("show", "get-url", "-v", "--verbose")}
# The option keys (`_shell_lex.options`: a long name read in full, or the short letter git spells it with) of each
# subcommand's dry run. `-n` is a dry run only where git means it so: `commit -n` skips the hooks, `fetch -n` fetches no
# tags, and `merge -n` and `revert -n` are `--no-commit`.
DRY_RUNS = {"add": ("n", "dry-run"), "rm": ("n", "dry-run"), "mv": ("n", "dry-run"), "clean": ("n", "dry-run"),
            "push": ("n", "dry-run"), "fetch": ("dry-run",), "commit": ("dry-run",)}
# `git branch`'s options that write a branch, and the ones that put it in list mode.
BRANCH_WRITES = frozenset(("d", "D", "delete", "m", "M", "move", "c", "C", "copy", "f", "force", "u",
                           "set-upstream-to", "unset-upstream", "edit-description", "track", "no-track"))
BRANCH_LISTS = frozenset(("l", "list", "a", "all", "r", "remotes", "contains", "no-contains", "merged", "no-merged",
                          "points-at", "show-current"))
# `git tag`'s options that put it in list mode (`--sort` and `--format` do not: `git tag --sort=x v1` creates v1), and
# the ones that create, sign or delete a tag.
TAG_LISTERS = frozenset(("l", "n", "contains", "no-contains", "points-at", "merged", "no-merged"))
TAG_MAKERS = frozenset(("a", "s", "u", "f", "m", "F", "e", "d", "cleanup", "trailer", "create-reflog"))
APPLY_REPORTS = frozenset(("check", "stat", "numstat", "summary"))
# A subcommand's first operand after which git runs the remaining words as a command line, the options it takes before
# them, and where git runs it: at the top of the work tree (git-bisect(1) `run`) or inside it (git-submodule(1)
# `foreach`, in each submodule).
CODE_OPERANDS = {("bisect", "run"): ((), TOP), ("submodule", "foreach"): (("--recursive", "-q", "--quiet"), INSIDE)}
# `git config`'s subcommand words with whether each writes (its option keys are `CONFIG_*_FLAGS`).
CONFIG_SUBCOMMANDS = {"get": False, "list": False, "set": True, "unset": True, "rename-section": True,
                      "remove-section": True, "edit": True}

# One word the shell does not hold, as `form` reads it: a caller marks it `None`, or by a word of its own (`unread`).
UNREAD = "\0unread"
# One file or directory a call writes: `at` indexes the word after the subcommand that holds it and `path` is the path
# (the word, or the value an `--option=` word carries); both None for the directory git runs in. `removed` says it
# removes the path, `subtree` that it reaches everything under it (a directory made or removed).
File = namedtuple("File", "at path removed subtree")
# What one call writes: `kinds` the places (`KINDS`; `files` iff a file is named or may be), `files` each file its words
# name, `extra` what they do not: "" nothing, "file" one file an unread word may name, "any" a path anywhere (a program
# an option or an unread word may run, a file the words leave unnamed, a command no row bounds).
Form = namedtuple("Form", "kinds files extra")


def _options():
    import os
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    from _shell_lex import options
    return options


def config_form(rest, unread=None):
    """(sub, writes, operands, flags, scope_file) of `git config` over `rest`, its words after `config`, where a word
    equal to `unread` is one the shell does not hold: `sub` its subcommand word (`set`, `get`, ...) or None, `writes`
    whether it may change a setting (an unread word may make it a write), `operands` its key and value words after
    any subcommand word, `flags` its option keys (`options`: a long name a typed prefix can mean, every candidate when
    it is ambiguous, and a short letter), and `scope_file` its `-f`/`--file` value (None when absent). A `--blob`
    reads."""
    rest = [UNREAD if word is None or word == unread else word for word in rest]
    unread = UNREAD
    parsed = _options()(rest, *GIT_OPTIONS["config"])
    flags, operands = parsed.flags, list(parsed.operands)
    scope_file = (parsed.values.get("f") or [None])[-1] or None
    sub = operands[0] if operands and operands[0] in CONFIG_SUBCOMMANDS else None
    if "blob" in flags:
        writes_ = False
    elif sub is not None:
        writes_, operands = CONFIG_SUBCOMMANDS[sub], operands[1:]
    elif flags & set(CONFIG_WRITE_FLAGS):
        writes_ = True
    elif flags & set(CONFIG_READ_FLAGS):
        writes_ = False
    else:
        writes_ = len(operands) != 1 or operands[0] == unread
    return sub, writes_, operands, flags, scope_file


def form(sub, rest, unread=None, splits=None):
    """What `git <sub> <rest>` writes: `rest` the words after the subcommand, each a str or None (a word the shell does
    not hold), or equal to `unread` where the caller marks one by a word of its own; `splits[i]` is True where an unread
    word may be several (an unquoted expansion). The one reader of a call's form, so each consumer asks it, and none
    keeps a list of its own: the floor's same-call rules (`_commit_scope`), the write grammar (`_shell_writes`), the
    sidecar guard and the wait guard.
    An unread word in the position of an option may be any option, so it voids every reduction below to the widest
    form and may run a program or write a file; one that is the value of an option is no option, unless it may split.
    An option spelled short of its full name proves a form only where it writes more (`options` reads every candidate)."""
    words = [UNREAD if word is None or word == unread else word for word in rest]
    head = words.index("--") if "--" in words else len(words)
    parsed = _options()(words, *GIT_OPTIONS.get(sub, NO_OPTIONS))
    taken = {at for ats in parsed.where.values() for at in ats}
    split = list(splits or ())
    loose = any(word == UNREAD and (i not in taken or (i < len(split) and split[i])) for i, word in enumerate(words[:head]))
    kinds = _kinds(sub, words, parsed, loose)
    files, extra = _files(sub, words, parsed, loose, head, split)
    if kinds >= KINDS:
        extra = "any"
    if files or extra:
        kinds = kinds | {"files"}
    else:
        kinds = kinds - {"files"}
    return Form(kinds, tuple(files), extra)


def _kinds(sub, words, parsed, loose):
    """The places `git <sub> <words>` writes in the form `parsed` (`options` over `words`) reads: the table's row
    (`writes`), reduced where a list, dry-run or index-only form of the subcommand writes less. An unread option word
    (`loose`) proves no reduction that an option decides."""
    kinds = writes(sub)
    if not kinds:
        return kinds
    first = words[0] if words else None
    if sub == "reflog":  # `git reflog <ref>` and `git reflog <options>` are `reflog show`; only expire and delete write
        return kinds if first in ("expire", "delete", UNREAD) else frozenset()
    if sub in LISTS:
        if (first in LISTS[sub]) if words else sub != "stash":
            return frozenset()
        return kinds | {"index"} if (sub, first) == ("submodule", "add") else kinds
    if sub == _object_writer():  # it writes the object only with `-w`
        return kinds if "-w" in words or UNREAD in words else frozenset()
    if sub == "symbolic-ref":
        named = [word for word in words if not word.startswith("-")]
        return kinds if len(named) != 1 or {"-d", "--delete"} & set(words) else frozenset()
    if sub == "config":
        return kinds if config_form(words, UNREAD)[1] else frozenset()
    if sub == "bundle":  # `create` makes a file; `unbundle` fills the object database; `verify` and `list-heads` read
        return kinds if first in ("create", UNREAD) else kinds & {"objects"} if first == "unbundle" else frozenset()
    if loose:
        return kinds
    flags, exact = parsed.flags, parsed.exact
    if any((key in flags) if len(key) == 1 else key in exact for key in DRY_RUNS.get(sub, ())):
        return frozenset()
    if sub == "branch":
        return kinds if flags & BRANCH_WRITES or (parsed.operands and not flags & BRANCH_LISTS) else frozenset()
    if sub == "tag":
        if not flags & TAG_MAKERS and flags & (TAG_LISTERS | {"v"}):
            return frozenset()
        return kinds if parsed.operands else frozenset()
    wide = flags & set(WORKTREE_OPTIONS.get(sub, ()))
    if sub == "apply":
        if exact & APPLY_REPORTS and "apply" not in flags:
            return frozenset()  # a report applies nothing
        tree = "tree" if not ("cached" in exact and not wide) else ""
        index = "index" if flags & {"cached", "index", "3way", "3"} else ""
        return frozenset(place for place in (tree, index) if place)
    if sub in ("merge", "cherry-pick", "revert", "rebase", "am") and "quit" in exact:
        return frozenset(("refs",))  # it drops the operation's state and leaves the index and the work tree as they are
    if sub == "merge" and "continue" in exact:
        return frozenset(("refs",))  # it records the merge commit from the index
    if sub == "rm" and "cached" in exact:
        return frozenset(("index",))
    if sub == "reset":
        return kinds if wide else frozenset(("index", "refs"))
    if sub == "restore":
        return frozenset(("index",)) if ("staged" in exact or "S" in flags) and not wide else kinds
    return kinds


def _files(sub, words, parsed, loose, head, split=()):
    """(files, extra) of `git <sub> <words>`: each file or directory its words name (an option value, an operand),
    and what they do not (`Form.extra`)."""
    files, extra = [], ""
    keys = FILE_OPTIONS.get(sub, ())
    if sub != "config" or config_form(words, UNREAD)[1]:
        for key in keys:
            for value, at in zip(parsed.values.get(key, ()), parsed.where.get(key, ())):
                if value == UNREAD:
                    extra = "file"
                elif value and at is not None:
                    files.append(File(at, value, False, key in DIRECTORY_OPTIONS.get(sub, ())))
    runners = set(RISKY.get(sub, ())) - set(keys)
    if parsed.flags & runners:
        extra = "any"
    elif loose:
        extra = "any" if runners else "file" if keys else extra
    operand = parsed.operands[0] if parsed.operands else None
    if (sub, operand) in CODE_OPERANDS or (sub in {each for each, _ in CODE_OPERANDS} and UNREAD in words[:head]):
        extra = "any"  # a command line it runs
    placed = _operand_files(sub, words, parsed, bool(files), split)
    if placed is not None:
        files += placed[0]
        extra = placed[1] or extra
    elif "files" in writes(sub):
        extra = "any"  # a file the words do not name
    return files, extra


def _operand_files(sub, words, parsed, named, split=()):
    """([File], extra) for a subcommand whose operands name a file it writes, or None where it has no such operand.
    `named` is True when an option already named the file (`format-patch -o <dir>`); `split` marks each word that may
    be several."""
    at = parsed.operand_at
    unread = any(words[i] == UNREAD for i in at)
    if sub == "clone":  # `clone <repository> [<directory>]`: the directory, else a new one in the directory git runs in
        if unread:
            return [], "any"
        return ([File(at[1], words[at[1]], False, True)] if len(at) > 1 else [File(None, None, False, True)] if at else []), ""
    if sub in ("init", "init-db"):  # `init [<directory>]`: the directory, else the directory git runs in
        if unread:
            return [], "any"
        return ([File(at[0], words[at[0]], False, True)] if at else [File(None, None, False, True)]), ""
    if sub == "bundle":  # `bundle create <file> <revisions>`
        if len(at) < 2 or words[at[0]] != "create":
            return [], ""
        return ([], "any") if words[at[1]] == UNREAD else ([] if words[at[1]] == "-" else [File(at[1], words[at[1]], False, False)], "")
    if sub in ("pack-objects", "index-pack"):  # `pack-objects <base-name>`, `index-pack <pack>` (its `.idx` beside it)
        if "stdout" in parsed.exact or "stdin" in parsed.exact or not at or (sub == "index-pack" and named):
            return [], ""
        return ([], "any") if words[at[0]] == UNREAD else ([File(at[0], words[at[0]], False, False)], "")
    if sub == "format-patch":  # the patches land in `-o <directory>`, else in the directory git runs in
        return ([] if named or "stdout" in parsed.exact else [File(None, None, False, False)]), ""
    if sub == "worktree":
        return _worktree_files(words, split)
    if sub == "maintenance":  # `start` and `stop` write the scheduler's files
        return [], ("any" if words[:1] in (["start"], ["stop"], [UNREAD]) else "")
    return None


# `git worktree <action>`'s options (`git worktree <action> -h`, git 2.54), as `_shell_lex.options` reads them.
_WORKTREE_ACTIONS = {
    "add": ("bB", ("force", "detach", "checkout", "lock", "orphan", "quiet", "track", "guess-remote",
                   "relative-paths"), ("reason",)),
    "remove": ("", ("force",), ()),
    "move": ("", ("force",), ()),
}


def _worktree_files(words, splits=()):
    """([File], extra) of `git worktree <words>`: none for `list` and `prune`, which touch only the git directory; the
    tree `add` creates and the tree `remove` deletes, each a subtree at its path operand; for `move`, the source removed
    and the destination written. The words are read with git's own options (`_WORKTREE_ACTIONS`); `splits[i]` is True
    where the unread word `words[i]` may be several. Any other form, a call with too few operands, or an unread word
    that may be an option, an operand or several words names none."""
    if not words or words[0] == UNREAD:
        return [], "any"
    action, rest = words[0], words[1:]
    if action in ("list", "prune"):
        return [], ""
    if action not in _WORKTREE_ACTIONS:
        return [], "any"
    parsed = _options()(rest, *_WORKTREE_ACTIONS[action])
    taken = {at for ats in parsed.where.values() for at in ats}
    split = list(splits or ())[1:]
    if any(word == UNREAD and (k not in taken or (k < len(split) and split[k])) for k, word in enumerate(rest)):
        return [], "any"
    operands = list(zip(parsed.operand_at, parsed.operands))
    shape = {"add": 1, "remove": 1, "move": 2}[action]
    if len(operands) < shape or (action != "add" and len(operands) != shape):
        return [], "any"
    if action == "move":
        (src, _), (dst, _) = operands[:2]
        return [File(src + 1, rest[src], True, True), File(dst + 1, rest[dst], False, True)], ""
    return [File(operands[0][0] + 1, operands[0][1], action == "remove", True)], ""


# -- the shell code a call runs ----------------------------------------------------------------------------------------
# git runs some of a call's words as code: a code option's value (`CODE_OPTIONS`), the words after a code operand
# (`CODE_OPERANDS`), the value of a configuration key that names a command, set by `-c`, `clone -c` or `git config`
# (`CODE_KEYS`), and the value of an environment name that names one (`PROGRAM_ENV`). `code` is the one reader of which
# words those are. Each consumer walks a body as it walks a `bash -c` body, and reads code the words do not hold as code
# that may do anything. A hook is code in a file: `hook_dirs` names the directories a call runs hooks from, and a
# consumer that holds what the same command wrote earlier reads each hook file it finds there (`_shell_writes`). Code in
# a file the command did not write (a hook, an installed alias, a configuration file's key, a script by its path) is
# outside the command's text.

# The configuration keys whose value is a command git runs (git-config(1); a section and a key name, `*` a subsection
# or, for `alias` and `pager`, any key name). An alias is code only as a `!` command; a credential helper is a `!`
# command, a program by its path, or the `git credential-<name>` its name runs.
CODE_KEYS = ("alias.*", "core.editor", "sequence.editor", "core.pager", "pager.*", "core.sshcommand", "core.askpass",
             "core.fsmonitor", "core.gitproxy", "core.alternaterefscommand", "credential.helper", "credential.*.helper",
             "diff.external", "diff.*.command", "diff.*.textconv", "merge.*.driver", "filter.*.clean",
             "filter.*.smudge", "filter.*.process", "mergetool.*.cmd", "difftool.*.cmd", "gpg.program",
             "gpg.*.program", "gpg.ssh.defaultkeycommand", "interactive.difffilter", "sendemail.sendmailcmd",
             "sendemail.tocmd", "sendemail.cccmd", "sendemail.headercmd", "sendemail.smtpserver",
             "remote.*.uploadpack", "remote.*.receivepack", "uploadpack.packobjectshook", "browser.*.cmd", "man.*.cmd",
             "imap.tunnel", "remote.*.url", "remote.*.pushurl", "url.*.insteadof", "url.*.pushinsteadof")
# The keys whose value (or, for `url.<base>.insteadOf`, whose subsection) is a remote URL: its code is the command an
# `ext::` URL runs (`url_code`).
URL_KEYS = ("remote.*.url", "remote.*.pushurl", "url.*.insteadof", "url.*.pushinsteadof")
# The keys whose value never names a program git runs. Any other key may (an include, a hooks directory, a tool's
# name, a key this table does not list), so a call that sets one runs code its words do not hold.
INERT_KEYS = ("user.name", "user.email", "core.quotepath", "core.autocrlf", "safe.directory", "init.defaultbranch")
INERT_SECTIONS = ("color.", "advice.")
# The environment names whose value is a command git runs (git(1)): a diff driver, a transport, an editor, a credential
# prompt, a proxy, a pager (`git grep -O` runs one without a terminal).
PROGRAM_ENV = ("GIT_EXTERNAL_DIFF", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "EDITOR",
               "VISUAL", "GIT_ASKPASS", "SSH_ASKPASS", "GIT_PROXY_COMMAND", "GIT_PAGER", "PAGER")

# One body: `text` the shell code, and `place` where git runs it (`code_directory`).
Body = namedtuple("Body", "text place")
# What a call runs: `bodies`, and `unheld` True where it may run code its words do not hold.
Code = namedtuple("Code", "bodies unheld")


def inert_key(key):
    """True when the configuration key `key` never names a program git runs (`INERT_KEYS`, by git's case rule for
    section and key names); an unread key may be any."""
    key = None if key is None or key == UNREAD else key.lower()
    return key is not None and (key in INERT_KEYS or key.startswith(INERT_SECTIONS))


def _code_key(key):
    """The `CODE_KEYS` pattern the configuration key `key` matches, else None. A section and a key name compare without
    case; a subsection is everything between them."""
    section, _, rest = key.partition(".")
    subsection, _, name = rest.rpartition(".")
    for pattern in CODE_KEYS:
        p_section, _, p_rest = pattern.partition(".")
        p_sub, _, p_name = p_rest.rpartition(".")
        if p_section == section.lower() and (
                (p_sub == "*" and subsection and p_name == name.lower())
                or (not p_sub and not subsection and p_name in ("*", name.lower()))):
            return pattern
    return None


def config_code(key, value):
    """The shell code the configuration `key` set to `value` makes git run, "" for a code key whose value runs nothing
    (an empty value resets a list, a URL of a transport that runs no command, an alias of git words), or None where the
    key may name a command these keys do not hold (`CODE_KEYS`). A value equal to `UNREAD` comes back as it is."""
    pattern = _code_key(key)
    if pattern is None or value == UNREAD:
        return None if pattern is None else value
    if pattern in URL_KEYS:
        return url_code(key.partition(".")[2].rpartition(".")[0] if pattern.startswith("url.") else value)
    if pattern == "alias.*":  # an alias of git words is read where a call names it (`expanded`)
        return value[1:] if value.startswith("!") else ""
    if pattern in ("credential.helper", "credential.*.helper") and value:
        if value.startswith("!"):
            return value[1:]
        absolute = value.startswith(("/", "\\")) or (len(value) > 1 and value[1] == ":")
        return value if absolute else "git credential-" + value
    return value


def _join(words):
    import shlex
    return " ".join(shlex.quote(word) for word in words)


# The subcommands whose words name a remote by URL, and where git runs the command an `ext::` URL names
# (git-remote-ext(1)): at the top of the work tree, or, for a clone, in the directory the call runs in (both observed on
# git 2.54). `remote add`/`set-url` and `submodule add` store or clone the URL; a later call runs it at the top.
URL_PLACES = {"fetch": TOP, "pull": TOP, "push": TOP, "ls-remote": TOP, "archive": TOP, "fetch-pack": TOP,
              "send-pack": TOP, "remote": TOP, "submodule": TOP, "clone": HERE}
_SERVICES = {"push": "receive-pack", "send-pack": "receive-pack", "archive": "upload-archive"}


def url_code(url, service="upload-pack"):
    """The shell text of the command the remote URL `url` runs, its words quoted for the shell, else "": an `ext::<command>
    <arguments>` URL runs `<command>` with its arguments and no shell between (git-remote-ext(1)). Its arguments split
    at an unescaped space; `% ` is a space, `%%` a percent sign, `%s`/`%S` the service's short and long name, and an
    argument starting `%G` or `%V` is no argument. git refuses any other placeholder and a trailing `%`, so that URL runs
    nothing. A URL of any other transport runs no command its text holds."""
    if not isinstance(url, str) or not url.startswith("ext::"):
        return ""
    text, argv, i = url[5:], [], 0
    names = {" ": " ", "%": "%", "s": service, "S": "git-" + service}
    while i < len(text):
        j, escape, special = i, False, False
        while j < len(text) and (escape or text[j] != " "):
            if escape:
                if text[j] in "GV" and j == i + 1:
                    special = True
                elif text[j] not in names:
                    return ""
                escape = False
            else:
                escape = text[j] == "%"
            j += 1
        if escape:
            return ""
        if not special:
            arg, escape = [], False
            for char in text[i:j]:
                if escape:
                    arg.append(names[char])
                    escape = False
                elif char == "%":
                    escape = True
                else:
                    arg.append(char)
            argv.append("".join(arg))
        i = j + 1
    return _join(argv) if argv else ""


def _lex_words(text):
    import os
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    from _shell_lex import lex
    parsed = lex(text)
    if len(parsed) != 1 or parsed[0].substitutions:
        return None
    return [word.value for word in parsed[0].words]


def alias_words(value):
    """The git words an alias of git words runs, its subcommand first, or None where it is more than the guard reads: a
    `!` shell command, a second command or a substitution, or a leading option other than the ones git takes in an
    alias and that change nothing the guard reads (`-p`, and `-c` with a key that never names a program). git refuses
    every other leading option in an alias (observed on git 2.54: it "changes environment variables"), and a `-c` of
    another key or `--config-env` may name a command."""
    words = _lex_words(value) if isinstance(value, str) else None
    if not words or words[0].startswith("!"):
        return None
    found, at = leading(words)
    for option in found:
        if option.name == "-p" or (option.name == "-c" and option.takes and option.value is not None
                                   and inert_key(option.value.partition("=")[0])):
            continue
        return None
    return words[at:] if at < len(words) else None


def expanded(args, unread=None, depth=5):
    """`args` (the words after `git`) with the subcommand an alias this call sets itself (`-c alias.<name>=<git words>`)
    names replaced by the alias's words, as git runs it. A `!` alias leaves `args` as they are: its shell code is
    `code`'s, read from the `-c` itself. None where the alias is one `alias_words` does not read, or a chain deeper than
    `depth`. A name git owns (`WRITES`) is never an alias, and an installed alias is git's configuration, which the
    caller reads."""
    args = [UNREAD if word is None or (unread is not None and word == unread) else word for word in args]
    for _ in range(depth):
        found, i = leading(args)
        if i >= len(args) or args[i] == UNREAD or args[i] in WRITES:
            return args
        value = None
        for option in found:
            if option.name == "-c" and option.takes and option.value not in (None, UNREAD):
                key, _, text = option.value.partition("=")
                if key.lower() == "alias." + args[i].lower():
                    value = text
        if value is None or value.startswith("!"):
            return args  # a `!` alias is shell code, which `code` reads from the `-c` itself
        words = alias_words(value)
        if words is None:
            return None
        args = args[:i] + words + args[i + 1:]
    return None


def config_env_names(args):
    """The environment names the git call over `args` reads its configuration from: each `--config-env=<key>=<name>`
    before its subcommand (git(1)) that is a shell name. A reader of the environment the call runs with keeps these."""
    return frozenset(name for option in leading(args)[0] if option.name == "--config-env"
                     for name in [(option.value or "").partition("=")[2]] if name.isascii() and name.isidentifier())


def _config_items(found, env):
    """Each configuration item (`key=value`, or `UNREAD`) the call sets for itself: its `-c` options (`found`,
    `leading`'s), a `--config-env=<key>=<name>` whose value `env` holds, and the environment's `GIT_CONFIG_COUNT` pairs
    and `GIT_CONFIG_PARAMETERS` (git-config(1) ENVIRONMENT)."""
    for option in found:
        if option.name == "-c":
            yield option.value if option.takes and option.value is not None else UNREAD
        elif option.name == "--config-env":
            key, _, name = (option.value or "").partition("=")
            held = env.get(name) if name else None
            yield UNREAD if not key or held is None or held == UNREAD else "%s=%s" % (key, held)
    count = env.get("GIT_CONFIG_COUNT")
    if count is not None:
        if not count.isdigit():
            yield UNREAD
        for n in range(int(count) if count.isdigit() else 0):
            key, value = env.get("GIT_CONFIG_KEY_%d" % n), env.get("GIT_CONFIG_VALUE_%d" % n)
            yield UNREAD if UNREAD in (key, value) or key is None else "%s=%s" % (key, value or "")
    params = env.get("GIT_CONFIG_PARAMETERS")
    if params is not None:  # git's own form: each item a shell-quoted word
        items = None if params == UNREAD else [] if not params.strip() else _lex_words(params)
        yield from (items if items is not None else [UNREAD])


def code(args, env=None, unread=None, config=()):
    """`Code(bodies, unheld)`: the shell code the git call over `args` (the words after `git`, global options included)
    runs, run with `env` ({name: value | None}, the names it sets; a None value is unset). A word or value that is None
    or equal to `unread` is one the shell does not hold. `config` holds the configuration items (`key=value`, or
    `UNREAD`) the call reads from files the same command wrote (`_shell_code`), read as a `-c` item is. The one reader of
    which words of a call are code: every consumer walks each body, and reads `unheld` as code that may do anything (an
    unread value where code stands, an unread word where a code option or operand may stand, a key that may name a
    command, a global option that may name any configuration). An alias the call sets for itself is read as the call
    git runs (`expanded`)."""
    marked = lambda value: UNREAD if value is not None and unread is not None and value == unread else value
    env = {name: marked(value) for name, value in (env or {}).items()}
    args = expanded(args, unread)
    if args is None:
        return Code([], True)
    bodies, unheld = [], False

    def take(text, place):
        nonlocal unheld
        if text is None or text == UNREAD or (unread is not None and text == unread):
            unheld = True
        elif text.strip():
            bodies.append(Body(text, place))

    def setting(item, place):
        nonlocal unheld
        key, eq, value = item.partition("=")
        if item == UNREAD or key == UNREAD:
            unheld = True
        elif not inert_key(key):
            text = config_code(key, value if eq else "")
            if text is None:
                unheld = True  # a key that may name a command: its code is not in the words
            else:
                take(text, place)

    for name, value in env.items():
        if name in PROGRAM_ENV and value is not None:
            take(value, TOP)
    found, i = leading(args)
    for item in list(_config_items(found, env)) + list(config):
        setting(item, TOP)
    if any(option.name not in GLOBAL_VALUE and option.name not in GLOBAL_FLAG for option in found):
        unheld = True  # an unread word, `--exec-path`
    if i >= len(args):
        return Code(list(dict.fromkeys(bodies)), unheld)
    sub, rest = args[i], args[i + 1:]
    if sub == UNREAD:
        return Code(list(dict.fromkeys(bodies)), True)
    head = rest.index("--") if "--" in rest else len(rest)
    if sub in URL_PLACES:
        for word in rest:
            url = word.partition("=")[2] if word.startswith("--") else word
            take(url_code(url, _SERVICES.get(sub, "upload-pack")) or "", URL_PLACES[sub])
    keys, place = CODE_OPTIONS.get(sub, ((), TOP))
    if keys:
        parsed = _options()(rest, *GIT_OPTIONS.get(sub, NO_OPTIONS))
        if sub == "filter-branch" and "d" in parsed.values:
            place = AWAY  # its `-d` directory holds the scratch tree
        for key in keys:
            for value in parsed.values.get(key, ()):
                take(value, place)
        taken = {at for ats in parsed.where.values() for at in ats}
        unheld |= any(word == UNREAD and k not in taken for k, word in enumerate(rest[:head]))
        for value in parsed.values.get("c", ()) if sub == "clone" else ():
            setting(value, AWAY)
    if sub in {each for each, _ in CODE_OPERANDS} or sub == "for-each-repo":
        parsed = _options()(rest, *GIT_OPTIONS.get(sub, NO_OPTIONS))
        first = parsed.operand_at[0] if parsed.operand_at else None
        if first is not None and sub == "for-each-repo":
            words = rest[first:]  # `git <words>` in each repository the configuration lists
            take(UNREAD if UNREAD in words else "git " + _join(words), AWAY)
        elif first is not None and rest[first] == UNREAD:
            unheld = True  # the word may be `run` or `foreach`
        elif first is not None and (sub, rest[first]) in CODE_OPERANDS:
            skip, place = CODE_OPERANDS[(sub, rest[first])]
            words = rest[first + 1:]
            while words and words[0] in skip:
                words = words[1:]
            if UNREAD in words:
                unheld = True
            elif words:
                # `bisect run` quotes every word for the shell; `submodule foreach` runs one word as shell code, and
                # several as a command and its arguments
                take(_join(words) if sub == "bisect" else " ".join([words[0]] + [_join([w]) for w in words[1:]]), place)
    if sub == "config":
        config, writes_, operands, flags, _scope = config_form(rest, UNREAD)
        if writes_ and (config == "rename-section" or "rename-section" in flags):
            unheld = True  # a section renamed into one whose keys name commands
        elif writes_ and operands:
            setting(operands[0] if operands[0] == UNREAD else "%s=%s" % (operands[0], (operands[1:] or [""])[0]), TOP)
    return Code(list(dict.fromkeys(bodies)), unheld)


def config_sets(args, unread=None):
    """[(key, value)] a `git config` call over `args` (the words after `git`) writes into a configuration file, so every
    later call of the same command reads it; `UNREAD` stands for a word the shell does not hold. [] for any other call."""
    args = [UNREAD if word is None or (unread is not None and word == unread) else word for word in args]
    i = leading(args)[1]
    if i >= len(args) or args[i] != "config":
        return []
    _sub, writes_, operands, _flags, _scope = config_form(args[i + 1:], UNREAD)
    if not writes_ or not operands:
        return []
    return [(operands[0], (operands[1:] or [""])[0])]


# The hook names git runs (githooks(5)); any call may run one: a ref update runs `reference-transaction`, an index
# write `post-index-change`, even under `git status` (observed on git 2.54).
HOOKS = ("applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit", "prepare-commit-msg",
         "commit-msg", "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive", "update",
         "proc-receive", "post-receive", "post-update", "reference-transaction", "push-to-checkout", "pre-auto-gc",
         "post-rewrite", "sendemail-validate", "fsmonitor-watchman", "p4-changelist", "p4-prepare-changelist",
         "p4-post-changelist", "p4-pre-submit", "post-index-change")
# One directory whose hooks a call may run: `path` (None where the words do not hold it), what a relative `path` is
# read from (`TOP`, the work tree's top, or `HERE`, the call's directory), and where git runs a hook in it
# (`Body.place`).
HookDir = namedtuple("HookDir", "path base place")


def hook_dirs(args, env=None, persisted=(), unread=None):
    """[HookDir] the git call over `args` (the words after `git`), run with `env`, may run hooks from: `$GIT_DIR/hooks`
    (`.git/hooks` at the top, or the `--git-dir`/`GIT_DIR` directory's), each `core.hooksPath` the call sets for itself
    (`-c`, `--config-env`, the environment's configuration) or an earlier `git config` of the same command wrote
    (`persisted`, `config_sets`' pairs), read from the top (githooks(5); observed), and for a clone or an init the
    `hooks` of its template directory (`--template`, `GIT_TEMPLATE_DIR`, `init.templateDir`), copied into the new
    repository, whose hooks run there. A hook runs at the top of the work tree (observed). A `--git-dir` with no value
    names no directory, as an unread one does, and a `--template` with none names no template: git refuses the call.
    Only a hook file the same command wrote is code its text holds; the caller reads each from the files it holds."""
    marked = lambda value: UNREAD if value is None or (unread is not None and value == unread) else value
    env = {name: (None if value is None else marked(value)) for name, value in (env or {}).items()}
    args = expanded(args, unread) or [marked(word) for word in args]
    found, i = leading(args)
    git_dir = [option.value for option in found if option.name == "--git-dir"] or (
        [env["GIT_DIR"]] if env.get("GIT_DIR") is not None else [])
    dirs = [HookDir(None if git_dir[-1] in (None, UNREAD) else git_dir[-1].rstrip("/\\") + "/hooks", HERE, TOP)
            if git_dir else HookDir(".git/hooks", TOP, TOP)]
    items = [(item.partition("=")[0].lower(), marked(item.partition("=")[2])) for item in _config_items(found, env)
             if item != UNREAD]
    items += [(str(key).lower(), marked(value)) for key, value in persisted]
    dirs += [HookDir(None if value == UNREAD else value, TOP, TOP) for key, value in items if key == "core.hookspath"]
    sub = args[i] if i < len(args) else None
    if sub in ("clone", "init"):
        parsed = _options()(args[i + 1:], *GIT_OPTIONS[sub])
        templates = list(parsed.values.get("template", ())) + [value for key, value in items if key == "init.templatedir"]
        if env.get("GIT_TEMPLATE_DIR") is not None:
            templates.append(env["GIT_TEMPLATE_DIR"])
        # an option with no value (git refuses the call) names no template
        dirs += [HookDir(None if value == UNREAD else value.rstrip("/\\") + "/hooks", HERE, AWAY) for value in templates
                 if value]
    return [each for each in dirs if each.path is None or each.path.strip()]


def code_directory(place, cwd, moved):
    """The directory a body runs in (`Body.place`), from the call's directory `cwd` (None: unknown; after a literal `-C`
    it is the directory `-C` names): `cwd` itself where git runs the body here, in the call's own directory, or at the
    top of the work tree or inside it and `cwd` is that top (it holds `.git`), and nothing in the call moves the
    repository (`moved`: `--git-dir`, `--work-tree`, `GIT_DIR`, `GIT_WORK_TREE`); else None, a directory the text does
    not fix. A body inside the top (a submodule, a scratch tree) is placed at the top, which holds it, so a path in it
    is judged as one in the work tree it lies in."""
    if place == AWAY or moved or not cwd:
        return None
    if place == HERE:
        return cwd
    import os
    import sys
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    from _win_path import drive_path
    return cwd if os.path.exists(os.path.join(drive_path(cwd), ".git")) else None


def bounded(sub):
    """True when `git <sub>` is a command git knows whose effect a kind bounds (`WRITES`, not `OPAQUE`): it reads its
    words as data, but for the code `code` names. A name no row holds (an alias, an extension, an unread word) may run
    its words."""
    return sub in WRITES and sub not in OPAQUE
