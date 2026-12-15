"""Re-runnable proof for tools/restate_scan.py, the cross-file duplicate-rule scan (S1b Job B).

The self-test runs the scan over the four known contradictions (Appendix B Claim 6), the owner and copy of each
planted by `_restate_scan_planted.py` so the proof runs without the never-ship fixture tree. When the local
fixture tree carries its frozen frequency table, labeled pairs and calibration, those are copied into the
planted tree too and the calibration case keeps its published numbers; without them the scan's model is
derived from the planted corpora and the labeled-corpus cases are skipped by name. Each silent case has a
sibling on the same corpus that fires. CLI cases run planted git repos under the system temp directory.

    python3 .claude/tests/test_restate_scan.py
"""
import hashlib
import json
import os
import re
import shutil
import stat
import contextlib
import io
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CLAUDE = os.path.abspath(os.path.join(HERE, ".."))
TOOLS = os.path.join(CLAUDE, "tools")
HOOKS = os.path.join(CLAUDE, "hooks")
TOOL = os.path.join(TOOLS, "restate_scan.py")
LIVE_FIX = os.path.join(HERE, "fixtures", "restate_scan")
FIX = tempfile.mkdtemp(prefix="restate_scan_planted_")
sys.path.insert(0, TOOLS)
sys.path.insert(0, HOOKS)
sys.path.insert(0, HERE)
import _restate_scan_planted as restate_scan_planted  # noqa: E402

SCOPE = {"paths": [".claude/rules/*.md", ".claude/skills/**/*.md", ".claude/plans_in/*.md"],
         "rows_dir": ".claude/instruction_rows"}

# Appendix B Claim 6: owner line(s) and copy line per instance, normalized; I6.3 accepts either owner line.
I6 = {
    "i6_1": (["never by its launch's own shell or by a monitor"], ["arm an orchestrator-side staleness monitor"]),
    "i6_2": (["subagents cannot invoke workflow or agent"], ["an agent-tool subagent has no workflow tool"]),
    "i6_3": (["every panel runs small unless the owner widens it", "one seat for all mandates"],
             ["one seat per mandate at every tier"]),
    "i6_4": (["a plan-quota row takes the job first"], ["is the rule that misled"]),
}

OWNER = ("Never run a second native job while the five-hour window is above its threshold; the guard denies it "
         "and names the reset.")
NEAR = ("Never run a second native job while the five-hour window is over its threshold; the guard denies it and "
        "names the reset.")
OTHER = "Always stage the lock file as HEAD plus the new rows only, before the commit hook reads it."

# The --changed cases: SP_SIBLING sits in the same paragraph as the rewritten sentence, so the hunk's line
# range covers it; SP_TWIN is written by the change and already has a home in another file.
SP_SIBLING = "Never run two native jobs at once; the guard denies the second one."
SP_OLD = "Always stage the lock file as HEAD plus the new rows before the hook reads it."
SP_NEW = "Always stage the lock file as HEAD plus the new rows, once per commit."
SP_TWIN = "Never keep the quuxite plinth beside the flumph glorp at dawn."
SP_OTHER = "Always seal the tempest ledger while the quuxite plinth cools."
SP_INSERTED = "Observed: the ledger stays sealed for the whole run."

# A chain A-B, B-C, C-D: each link shares two invented tokens and no other pair shares a content token.
CHAIN = {".claude/rules/a.md": "Never touch the zorblax gizmo.\n",
         ".claude/rules/b.md": "Never move the zorblax gizmo beside the quuxite plinth.\n",
         ".claude/rules/c.md": "Always keep the quuxite plinth near the flumph glorp.\n",
         ".claude/rules/d.md": "Only feed the flumph glorp at dawn.\n"}


def _rm(path):
    def _onerror(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=_onerror)


def git(repo, *args, env=None):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8",
                          check=True, env=env).stdout


def write(repo, rel, text):
    p = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def mkrepo(tmp, name, files, scope=SCOPE):
    repo = os.path.join(tmp, name)
    os.makedirs(repo)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    if scope is not None:
        write(repo, ".claude/skills/project_subsystems/adaptation.json", json.dumps({"instruction_scope": scope}))
    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    return repo


def run(repo, *args, env=None):
    p = subprocess.run([sys.executable, TOOL, "--repo", repo, *args], capture_output=True, text=True,
                       encoding="utf-8", env=env)
    return p.returncode, p.stdout, p.stderr


def groups_of(repo, *args, env=None):
    rc, out, err = run(repo, "pairs", "--json", *args, env=env)
    if rc != 0:
        raise AssertionError("pairs exited %d: %s %s" % (rc, out, err))
    return json.loads(out)


def holds(groups, *needles):
    """True when one group holds a member containing each needle."""
    for g in groups:
        texts = [m["text"] for m in g["members"]]
        if all(any(n in t for t in texts) for n in needles):
            return True
    return False


def pair_set(groups):
    """Every pair the output reports, as sorted hash pairs; each appears in exactly one group."""
    return {tuple(sorted((p["a"], p["b"]))) for g in groups for p in g["pairs"]}


def main():
    cases = []
    skips = []

    def case(label, ok):
        cases.append((label, bool(ok)))

    def skip(label):
        skips.append(label)

    try:
        import restate_scan as rs
    except ImportError as e:
        print("FAIL import restate_scan: %s" % e)
        for label in ("self-test: every I6 contradiction is a group", "silent and firing siblings", "calibration",
                      "CLI", "--changed centers on written units"):
            case(label, False)
        return _report(cases, skips)

    restate_scan_planted.plant(FIX, LIVE_FIX, rs)
    labeled_present = os.path.isfile(os.path.join(FIX, "labeled_pairs.jsonl"))

    # ---- self-test: the four planted contradictions, frozen frequencies ------------------------------
    model = rs.frozen_model(FIX)
    for name in sorted(I6):
        corpus = rs.load_fixture_case(FIX, name)
        out = rs.scan(corpus, model, rs.THRESHOLDS)
        owners, copies = I6[name]
        oh = {u.key for u in corpus if any(q in u.norm for q in owners)}
        ch = {u.key for u in corpus if any(q in u.norm for q in copies)}
        direct = [p for g in out["groups"] for p in g["pairs"]
                  if (p["a"] in oh and p["b"] in ch) or (p["a"] in ch and p["b"] in oh)]
        chans = sorted({c for p in direct for c in p["channels"]})
        case("self-test: %s's owner line and copy line are a candidate pair in one group (channels %s)"
             % (name, ",".join(chans) or "-"), bool(oh) and bool(ch) and bool(direct))

    # ---- silent cases with firing siblings, in-process, frozen frequencies --------------------------
    def corpus_of(files):
        return rs.corpus_from_texts(files)

    same_file = rs.scan(corpus_of({".claude/rules/a.md": OWNER + "\n\n" + NEAR + "\n"}), model, rs.THRESHOLDS)
    cross = rs.scan(corpus_of({".claude/rules/a.md": OWNER + "\n", ".claude/rules/b.md": NEAR + "\n"}), model,
                    rs.THRESHOLDS)
    case("silent: a same-file near-copy makes no group", not same_file["groups"])
    case("fires: the same near-copy in another file makes a group", holds(cross["groups"], "over its threshold",
                                                                          "above its threshold"))
    unrelated = rs.scan(corpus_of({".claude/rules/a.md": OWNER + "\n", ".claude/rules/b.md": OTHER + "\n"}), model,
                        rs.THRESHOLDS)
    sibling = rs.scan(corpus_of({".claude/rules/a.md": OWNER + "\n",
                                 ".claude/rules/b.md": OTHER + "\n\n" + NEAR + "\n"}), model, rs.THRESHOLDS)
    case("silent: two unrelated normative sentences make no group", not unrelated["groups"])
    case("fires: a near-copy of one of them beside the other makes a group",
         holds(sibling["groups"], "over its threshold", "above its threshold")
         and not holds(sibling["groups"], "stage the lock file"))
    cite = rs.scan(corpus_of({
        ".claude/skills/budget/SKILL.md": "# Budget\n\n## 3. Windows\n\nA plan-quota row takes the job first.\n\n"
                                          "## 4. Other\n\nA plan-quota row is listed in the registry.\n",
        ".claude/rules/c.md": "Per `budget` §3, a plan-quota row pays only when every plan window is exhausted.\n"}),
        model, rs.THRESHOLDS)
    case("fires: a `skill` §N citation pairs the citing unit with a unit of that section sharing two terms",
         holds(cite["groups"], "takes the job first", "Per `budget` §3")
         and any(g["citedOwner"] == ".claude/skills/budget/SKILL.md" for g in cite["groups"]))
    case("silent: the citation does not pair with a unit outside the cited section",
         not holds(cite["groups"], "listed in the registry", "Per `budget` §3"))

    # ---- groups are a center and its direct partners, never a connected component ------------------
    chain_units = corpus_of(CHAIN)
    hid = {os.path.splitext(os.path.basename(u.path))[0]: u.key for u in chain_units}
    chain = rs.scan(chain_units, model, rs.THRESHOLDS)
    keys = [tuple(sorted((p["a"], p["b"]))) for g in chain["groups"] for p in g["pairs"]]
    links = {tuple(sorted((hid[x], hid[y]))) for x, y in ("ab", "bc", "cd")}
    case("fires: each link of an A-B, B-C, C-D chain is a candidate pair", set(keys) == links)
    case("chain: no group holds both A and D", not holds(chain["groups"], "touch the zorblax", "at dawn"))
    case("a pair appears once across the output, in a group whose center it touches, and the group id hashes "
         "the center plus its sorted partners",
         len(keys) == len(set(keys))
         and all(g.get("center") and all(g["center"] in (p["a"], p["b"]) for p in g["pairs"])
                 and g["id"] == hashlib.sha256("\n".join(
                     [g["center"]] + sorted(m["hash"] for m in g["members"] if m["hash"] != g["center"])
                 ).encode("utf-8")).hexdigest()[:12]
                 for g in chain["groups"]))

    # ---- second-stage filter: normative on both sides, two content tokens outside the harness vocabulary ------
    desc = rs.scan(corpus_of({".claude/rules/a.md": OWNER + "\n",
                              ".claude/rules/b.md": OWNER.replace("Never run", "Runs").replace("; the guard denies it "
                              "and names the reset", "") + "\n"}), model, rs.THRESHOLDS)
    case("silent: a description sentence never pairs with a rule sentence", not desc["groups"])
    one = rs.scan(corpus_of({
        ".claude/skills/budget/SKILL.md": "# Budget\n\n## 3. Windows\n\nA plan-quota row takes the job first.\n",
        ".claude/rules/c.md": "Per `budget` §3, pay only when every plan window is exhausted.\n"}), model,
        rs.THRESHOLDS)
    case("silent: a citation sharing one content token outside the stoplist is filtered",
         not holds(one["groups"], "takes the job first", "Per `budget` §3"))
    budget = ".claude/skills/budget/SKILL.md"
    budget_text = "# Budget\n\n## 3. Windows\n\nNever feed the zorblax gizmo before dawn.\n"
    pointer = rs.scan(corpus_of({
        budget: budget_text,
        ".claude/rules/c.md": "Which zorblax gizmo route applies follows `.claude/skills/budget/SKILL.md`.\n"}),
        model, rs.THRESHOLDS)
    case("silent: a pointer sentence citing a file does not pair with an unrelated sentence of that file",
         not holds(pointer["groups"], "feed the zorblax", "route applies"))
    named = rs.scan(corpus_of({
        budget: budget_text,
        ".claude/rules/c.md": "Which zorblax gizmo route applies follows `budget` §3.\n"}), model, rs.THRESHOLDS)
    case("fires: the same sentence naming the section pairs with a unit of that section",
         holds(named["groups"], "feed the zorblax", "route applies"))
    own = rs.scan(corpus_of({
        budget: "# Budget\n\n## 3. Windows\n\nWindows quotas reset weekly.\n",
        ".claude/rules/c.md": "Per `budget` §3 *Windows quotas*, never sleep.\n"}), model, rs.THRESHOLDS)
    case("silent: a citation whose shared tokens all come from its own reference text is filtered",
         not holds(own["groups"], "reset weekly", "never sleep"))
    anchor = rs.scan(corpus_of({".claude/rules/a.md": "Never poke the zorblax.\n",
                                ".claude/rules/b.md": "Always feed the zorblax.\n"}), model, rs.THRESHOLDS)
    case("fires: the anchor channel still pairs two normative units on one rare token",
         holds(anchor["groups"], "poke the zorblax", "feed the zorblax"))
    common = sorted(model.df, key=lambda t: (-model.df[t], t))[:2]
    # A small derived model has no token anywhere near STOPLIST_DF, so plant the frequency the filter
    # reads instead of depending on the frozen table's scale.
    vocab = dict(model.df)
    vocab.update({t: rs.THRESHOLDS.stoplist_df for t in common})
    vocab_model = rs.Model(vocab, max(model.n, rs.THRESHOLDS.stoplist_df * 2))
    stop = rs.scan(corpus_of({".claude/rules/a.md": "Never %s %s.\n" % tuple(common),
                              ".claude/rules/b.md": "Always %s %s.\n" % tuple(common)}), vocab_model, rs.THRESHOLDS)
    case("silent: two shared tokens that are both harness vocabulary are filtered", not stop["groups"])

    # ---- E1a center-scoped pairing: candidates form only around a center, so the cost falls and the
    # ---- pairs returned stay the full scan's pairs restricted to those touching a center -------------
    def centers_of(corpus, first_path):
        return {k for k, u in enumerate(corpus) if u.path == first_path}

    def cosine_calls(corpus, centers):
        """(cosine calls, result) for one scan. Wraps the method; wall time is machine-bound."""
        state = {"n": 0}
        orig = rs.Model.cosine

        def counted(self, a, b):
            state["n"] += 1
            return orig(self, a, b)
        rs.Model.cosine = counted
        try:
            out = rs.scan(corpus, model, rs.THRESHOLDS, centers=centers)
        finally:
            rs.Model.cosine = orig
        return state["n"], out

    for name in sorted(I6):
        corpus = rs.load_fixture_case(FIX, name)
        first = sorted({u.path for u in corpus})[0]
        centers = centers_of(corpus, first)
        chashes = {corpus[k].key for k in centers}
        full = rs.scan(corpus, model, rs.THRESHOLDS)
        scoped = rs.scan(corpus, model, rs.THRESHOLDS, centers=centers)
        case("center-scoped %s: the pairs it returns are the full scan's pairs touching a center" % name,
             pair_set(scoped["groups"])
             == {p for p in pair_set(full["groups"]) if p[0] in chashes or p[1] in chashes})
        n_scoped, _ = cosine_calls(corpus, {0})
        n_full, _ = cosine_calls(corpus, None)
        case("center-scoped %s: one center costs fewer cosine calls than the full scan (%d < %d)"
             % (name, n_scoped, n_full), n_scoped < n_full)

    if labeled_present:
        labeled_units = [o[k] for o in rs.load_labeled(FIX, model) for k in ("ua", "ub")]

        lfirst = sorted({u.path for u in labeled_units})[0]
        lcenters = centers_of(labeled_units, lfirst)
        lhashes = {labeled_units[k].key for k in lcenters}
        lfull = rs.scan(labeled_units, model, rs.THRESHOLDS)
        lscoped = rs.scan(labeled_units, model, rs.THRESHOLDS, centers=lcenters)
        case("center-scoped labeled corpus (%d units): same equality" % len(labeled_units),
             pair_set(lscoped["groups"])
             == {p for p in pair_set(lfull["groups"]) if p[0] in lhashes or p[1] in lhashes}
             and pair_set(lfull["groups"]))
    else:
        skip("center-scoped labeled corpus: the local labeled pairs are absent (the fixture tree never ships)")
    a_side = {k for k, u in enumerate(chain_units) if u.path.endswith("a.md")}
    case("center-scoped pairing keeps a pair with only ONE center; requiring both would drop it",
         pair_set(rs.scan(chain_units, model, rs.THRESHOLDS, centers=a_side)["groups"])
         == {tuple(sorted((hid["a"], hid["b"])))})

    tier_units = corpus_of({".claude/guards/common.md": OWNER + "\n\n" + NEAR + "\n"})
    twin_units = corpus_of({".claude/guards/common.md": OWNER + "\n", ".claude/guards/common_twin.md": NEAR + "\n"})
    channels = rs.pair_channels(twin_units[0], twin_units[1], model, rs.THRESHOLDS)
    case("a same-file tier copy forms no pair, though the same two sentences pair across files (channels %s)"
         % (",".join(channels) or "-"),
         bool(channels) and not rs.pair_channels(tier_units[0], tier_units[1], model, rs.THRESHOLDS)
         and not rs.scan(tier_units, model, rs.THRESHOLDS)["groups"])

    # ---- calibration reproduces the recorded rates ---------------------------------------------------
    with open(os.path.join(FIX, "calibration.json"), encoding="utf-8") as fh:
        rec = json.load(fh)
    t = rec["thresholds"]
    case("calibration: the tool's constants are the calibrated thresholds",
         (rs.THRESHOLDS.lexical_cutoff, rs.THRESHOLDS.anchor_cap, rs.THRESHOLDS.citation_rule,
          rs.THRESHOLDS.stoplist_df)
         == (t["lexical_cutoff"], t["anchor_cap"], t["citation_rule"], t["stoplist_df"]))
    if labeled_present:
        labeled = rs.load_labeled(FIX, model)
        got = rs.channel_rates(labeled, model, rs.THRESHOLDS)
        case("calibration: %d same=yes and %d same=no labeled pairs load"
             % (rec["labeled"]["yes"], rec["labeled"]["no"]),
             sum(1 for o in labeled if o["label"] == "yes") == rec["labeled"]["yes"]
             and sum(1 for o in labeled if o["label"] == "no") == rec["labeled"]["no"])
        for ch in ("lexical", "anchor", "citation", "union"):
            want = rec["rates"][ch]
            case("calibration: %s recall %.3f and negative rate %.3f reproduce" % (ch, want[0], want[1]),
                 all(abs(a - b) < 1e-9 for a, b in zip(got[ch], want)))
    else:
        skip("calibration rates: the local labeled pairs are absent (the fixture tree never ships)")

    # ---- CLI on planted repos --------------------------------------------------------------------------
    tmp = tempfile.mkdtemp(prefix="restate_scan_proof_")
    try:
        bare = mkrepo(tmp, "noscope", {".claude/rules/a.md": OWNER + "\n"}, scope=None)
        for cmd in (["pairs"], ["rule", "0123456789ab", "distinct", "--reason", "x"]):
            rc, out, err = run(bare, *cmd)
            case("missing instruction_scope: %s exits 2 naming the key" % cmd[0], rc == 2 and "instruction_scope" in out + err)
        withscope = mkrepo(tmp, "scoped", {".claude/rules/a.md": OWNER + "\n"})
        rc, out, err = run(withscope, "pairs")
        case("sibling: pairs exits 0 with a scope and prints its count line", rc == 0 and "restate_scan:" in out + err)
        rc, out, err = run(withscope, "selftest")
        case("selftest: a planted cross-file near-copy comes back as a group, exit 0", rc == 0)
        rc, out, err = run(bare, "selftest")
        case("selftest: with no instruction_scope it exits 2, never a pass", rc == 2)
        real_scan = rs.scan
        rs.scan = lambda corpus, model, thresholds, ruled=None, centers=None: {"groups": [], "counts": {}}
        try:
            with contextlib.redirect_stdout(io.StringIO()) as blind_out:
                blind_rc = rs.main(["--repo", withscope, "selftest"])
        finally:
            rs.scan = real_scan
        case("selftest: a scan that returns no group for the planted copy fails, exit 1",
             blind_rc == 1 and "FAIL" in blind_out.getvalue())

        repo = mkrepo(tmp, "rule", {".claude/rules/a.md": OWNER + "\n", ".claude/rules/b.md": NEAR + "\n",
                                    ".claude/rules/c.md": OTHER + "\n",
                                    ".claude/skills/x/SKILL.md": OTHER.replace("Always", "Always, in every drive,") + "\n"})
        before = groups_of(repo)
        case("fires: two groups before any ruling", holds(before, "over its threshold") and holds(before, "lock file"))
        gid = next(g["id"] for g in before if holds([g], "over its threshold"))
        rows_dir = os.path.join(tmp, "rows")
        rc, out, err = run(repo, "rule", gid, "distinct", "--reason", "different windows", "--rows-dir", rows_dir)
        case("rule: records a distinct ruling in the rows dir", rc == 0 and os.path.isfile(os.path.join(rows_dir, "rulings.jsonl")))
        with open(os.path.join(rows_dir, "rulings.jsonl"), encoding="utf-8") as fh:
            rows = [json.loads(l) for l in fh if l.strip()]
        case("rule: each row is keyed by sentence hashes and names both members' files",
             bool(rows) and all(re.fullmatch(r"[0-9a-f]{16}", r["a"]) and re.fullmatch(r"[0-9a-f]{16}", r["b"])
                                and all(p and os.path.isfile(os.path.join(repo, p)) for p in r["paths"])
                                for r in rows))
        after = groups_of(repo, "--rows-dir", rows_dir)
        case("silent: a group ruled distinct is suppressed", not holds(after, "over its threshold"))
        case("fires: the unruled group still prints", holds(after, "lock file"))
        write(repo, ".claude/rules/b.md", NEAR.replace("the reset", "the next reset") + "\n")
        edited = groups_of(repo, "--rows-dir", rows_dir)
        case("fires: the ruled group reappears after one member's sentence is edited", holds(edited, "next reset"))
        rc, out, err = run(repo, "rule", "ffffffffffff", "distinct", "--reason", "x", "--rows-dir", rows_dir)
        case("rule: an unknown group id exits 1", rc == 1)

        mir = mkrepo(tmp, "mirror", {".claude/rules/a.md": OWNER + "\n", ".claude/rules/b.md": NEAR + "\n"})
        write(mir, ".claude/tests/test_hold.py", "# holds a.md equal to b.md\n")
        mir_rows = os.path.join(tmp, "rows_mirror")
        mid = groups_of(mir)[0]["id"]
        rc, out, err = run(mir, "rule", mid, "mirror", "--reason", "intended copy", "--rows-dir", mir_rows)
        case("rule: a mirror ruling with no holder is refused and records nothing",
             rc != 0 and not os.path.isfile(os.path.join(mir_rows, "rulings.jsonl")))
        rc, out, err = run(mir, "rule", mid, "mirror", "--reason", "intended copy", "--held-by",
                           ".claude/tests/missing.py", "--rows-dir", mir_rows)
        case("rule: a mirror holder that is not a file in the repo is refused",
             rc == 1 and not os.path.isfile(os.path.join(mir_rows, "rulings.jsonl")))
        rc, out, err = run(mir, "rule", mid, "mirror", "--reason", "intended copy", "--held-by",
                           ".claude/tests/test_hold.py", "--rows-dir", mir_rows)
        with open(os.path.join(mir_rows, "rulings.jsonl"), encoding="utf-8") if rc == 0 else open(os.devnull) as fh:
            mrows = [json.loads(l) for l in fh if l.strip()]
        case("rule: a mirror ruling names its holder and is recorded",
             rc == 0 and len(mrows) == 1 and mrows[0]["ruling"] == "mirror"
             and mrows[0]["heldBy"] == ".claude/tests/test_hold.py")
        case("silent: a mirror-ruled pair no longer reads unruled", not groups_of(mir, "--rows-dir", mir_rows))
        rc, out, err = run(mir, "rule", mid, "distinct", "--reason", "x", "--held-by", ".claude/tests/test_hold.py",
                           "--rows-dir", mir_rows)
        case("rule: a distinct ruling takes no holder", rc != 0)

        same = mkrepo(tmp, "same", {".claude/rules/a.md": OWNER + "\n", ".claude/rules/b.md": OWNER + "\n"})
        same_groups = groups_of(same)
        case("fires: one sentence held by two files forms a group (%d)" % len(same_groups), len(same_groups) == 1)
        same_rows = os.path.join(tmp, "rows_same")
        if same_groups:
            run(same, "rule", same_groups[0]["id"], "distinct", "--reason", "x", "--rows-dir", same_rows)
        same_path = os.path.join(same_rows, "rulings.jsonl")
        with open(same_path, encoding="utf-8") if os.path.isfile(same_path) else open(os.devnull) as fh:
            same_ruled = [json.loads(l) for l in fh if l.strip()]
        case("rule: a ruling over one sentence in two files names both files, not one twice",
             len(same_ruled) == 1 and sorted(same_ruled[0]["paths"]) == [".claude/rules/a.md", ".claude/rules/b.md"])

        # ---- per-pair reasons: one center can pair with two partners for two different reasons ----------
        pairing = mkrepo(tmp, "pairing", {
            ".claude/rules/a.md": "Never run a second native job while the five-hour window is above its "
                                  "threshold; the guard denies it and names the reset.\n",
            ".claude/rules/b.md": "Never run a second native job while the five-hour window is above its threshold.\n",
            ".claude/rules/c.md": "Never run a second native job; the guard denies it and names the reset.\n"})
        two = [g for g in groups_of(pairing) if len(g["pairs"]) == 2]
        case("fires: the planted center pairs with two partners in one two-pair group (%d)" % len(two), len(two) == 1)
        if two:
            g = two[0]
            member = {m["hash"]: m for m in g["members"]}
            reasons = ["the threshold window is the subject of one pair",
                       "the reset clause is the subject of the other pair"]
            pair_rows = os.path.join(tmp, "rows_pairing")
            rc, out, err = run(pairing, "rule", g["id"], "distinct", "--reason", reasons[0],
                               "--reason", reasons[1], "--rows-dir", pair_rows)
            got = {}
            with open(os.path.join(pair_rows, "rulings.jsonl"), encoding="utf-8") if rc == 0 else open(os.devnull) as fh:
                for line in fh:
                    if line.strip():
                        row = json.loads(line)
                        got[tuple(sorted((row["a"], row["b"])))] = row["reason"]
            want = {tuple(sorted((member[p["a"]]["sha"], member[p["b"]]["sha"]))): reasons[i]
                    for i, p in enumerate(g["pairs"])}
            case("rule: a reason per pair lands on its own pair, in the order pairs prints them",
                 rc == 0 and got == want)
            one_rows = os.path.join(tmp, "rows_pairing_one")
            rc, out, err = run(pairing, "rule", g["id"], "distinct", "--reason", "one reason",
                               "--rows-dir", one_rows)
            with open(os.path.join(one_rows, "rulings.jsonl"), encoding="utf-8") if rc == 0 else open(os.devnull) as fh:
                shared = [json.loads(line)["reason"] for line in fh if line.strip()]
            case("rule: one reason still covers every pair of the group",
                 rc == 0 and shared == ["one reason"] * len(g["pairs"]))
            bad_rows = os.path.join(tmp, "rows_pairing_bad")
            rc, out, err = run(pairing, "rule", g["id"], "distinct", "--reason", "r1", "--reason", "r2",
                               "--reason", "r3", "--rows-dir", bad_rows)
            case("rule: a reason count that is neither one nor the pair count is refused, records nothing, "
                 "and prints the shape it accepts",
                 rc == 2 and not os.path.isfile(os.path.join(bad_rows, "rulings.jsonl"))
                 and "accepts:" in out + err and "example:" in out + err)
            text_rc, text_out, _ = run(pairing, "pairs")
            placed = []
            for p in g["pairs"]:
                refs = [re.escape("%s:%d" % (member[k]["path"], member[k]["line"])) for k in (p["a"], p["b"])]
                placed.append(next((n for n, line in enumerate(text_out.splitlines())
                                    if re.search(refs[0], line) and re.search(refs[1], line)), None))
            case("pairs: each pair prints its two members on one line, in the order rule takes reasons",
                 text_rc == 0 and None not in placed and len(set(placed)) == 2 and placed == sorted(placed))

        try:
            rs.revision_texts(os.path.join(tmp, "not_a_repo"), ["x.md"], "HEAD")
            unread = False
        except RuntimeError:
            unread = True
        case("a cat-file batch that fails raises rather than returning an empty corpus", unread)

        changed = groups_of(repo, "--changed", "--base", "HEAD")
        case("--changed keeps the group holding an edited unit", holds(changed, "next reset"))
        case("--changed drops the group with no edited unit", not holds(changed, "lock file"))

        chained = mkrepo(tmp, "chain", CHAIN)
        write(chained, ".claude/rules/a.md", "Never touch the zorblax gizmo twice.\n")
        cg = groups_of(chained, "--changed", "--base", "HEAD")
        case("--changed centers only on changed units: the edited unit's group holds its direct partner",
             holds(cg, "gizmo twice", "move the zorblax"))
        case("--changed centers only on changed units: no group reaches past the edited unit's partners",
             not holds(cg, "plinth near") and not holds(cg, "at dawn")
             and all(holds([g], "gizmo twice") for g in cg))

        cid = next(g["id"] for g in cg if holds([g], "gizmo twice"))
        case("rule --changed addresses the id printed by pairs --changed",
             run(chained, "rule", cid, "distinct", "--reason", "x", "--changed", "--base", "HEAD",
                 "--rows-dir", os.path.join(tmp, "rows_chain"))[0] == 0)
        split = mkrepo(tmp, "paths", CHAIN)
        write(split, ".claude/rules/a.md", "Never touch the zorblax gizmo twice.\n")
        write(split, ".claude/rules/c.md", "Always keep the quuxite plinth near the flumph glorp today.\n")

        def narrow(*operands):
            rc, out, _err = run(split, "pairs", "--json", "--changed", "--base", "HEAD", "--paths", *operands)
            return rc, (json.loads(out) if rc == 0 else [])

        def pairs_in(groups):
            return sum(len(g["pairs"]) for g in groups)

        wide = groups_of(split, "--changed", "--base", "HEAD")
        case("--paths control: without it every pair touching an edited file is reported (%d)" % pairs_in(wide),
             pairs_in(wide) == 3)
        rc, only_a = narrow(".claude/rules/a.md")
        case("--paths centers only the named file: the a-b pair is reported, the c pairs are not (rc %d, %d pair(s))"
             % (rc, pairs_in(only_a)),
             rc == 0 and pairs_in(only_a) == 1 and holds(only_a, "gizmo twice", "move the zorblax"))
        rc, only_c = narrow(".claude/rules/c.md")
        case("--paths narrowing to c reports the c pairs and drops the a pair (rc %d, %d pair(s))"
             % (rc, pairs_in(only_c)), rc == 0 and pairs_in(only_c) == 2 and not holds(only_c, "gizmo twice"))

        # ---- A --changed center is a sentence the change WROTE. An untouched sentence of the edited
        # ---- paragraph is the base-side version of that region, not a new unit, and pairing it with an
        # ---- identical sentence elsewhere printed the same location twice through the advisory's hash
        # ---- lookup. The rendering below names each pair's two member locations from the scan's own JSON.
        def rendered(groups):
            lines = []
            for g in groups:
                at = {m["hash"]: "%s:%s" % (m["path"], m["line"]) for m in g["members"]}
                lines += ["new %s ⇄ existing %s" % (at[p["a"]], at[p["b"]]) for p in g["pairs"]]
            return lines

        def self_shaped(lines):
            found = []
            for l in lines:
                m = re.match(r"new (\S+:\d+) ⇄ existing (\S+:\d+)", l)
                if m and m.group(1) == m.group(2):
                    found.append(l)
            return found

        para = lambda *s: " ".join(s)  # noqa: E731  one line, two sentences, so both units share its line
        sp1 = mkrepo(tmp, "written1", {".claude/rules/a.md": "# Rules\n\n" + para(SP_SIBLING, SP_OLD) + "\n",
                                       ".claude/rules/b.md": SP_SIBLING + "\n"})
        write(sp1, ".claude/rules/a.md", "# Rules\n\n" + para(SP_SIBLING, SP_NEW) + "\n")
        g1 = groups_of(sp1, "--changed", "--base", "HEAD")
        case("--changed: a sentence the change did not write is not a center, so an untouched sibling "
             "sentence of the rewritten paragraph forms no pair (%d group(s))" % len(g1), not g1)
        case("--changed: no rendered pair names one location on both sides (%s)" % (self_shaped(rendered(g1)) or "-"),
             not self_shaped(rendered(g1)))

        sp2 = mkrepo(tmp, "written2", {".claude/rules/a.md": "# Rules\n\n" + SP_OTHER + "\n",
                                       ".claude/rules/b.md": SP_TWIN + "\n"})
        write(sp2, ".claude/rules/a.md", "# Rules\n\n" + SP_TWIN + "\n")
        g2 = groups_of(sp2, "--changed", "--base", "HEAD")
        r2 = rendered(g2)
        case("--changed fires: a sentence the change wrote that duplicates another file's is a pair",
             any("a.md" in l and "b.md" in l for l in r2))
        case("--changed: a pair of two identical sentences names both homes, never one location twice (%s)"
             % (self_shaped(r2) or "-"),
             bool(g2) and not self_shaped(r2))

        sp3 = mkrepo(tmp, "written3", {".claude/rules/a.md": "# Rules\n\n" + para(SP_SIBLING, SP_OLD) + "\n",
                                       ".claude/rules/c.md": SP_SIBLING + "\n"})
        write(sp3, ".claude/rules/a.md",
              "# Rules\n\n" + SP_INSERTED + "\n\n" + para(SP_SIBLING, SP_NEW) + "\n")
        g3 = groups_of(sp3, "--changed", "--base", "HEAD")
        case("--changed: an insertion above the paragraph shifts its lines; the exclusion reads the text, "
             "so the untouched sibling is still no center (%d group(s))" % len(g3), not g3)
        case("--changed: the shifted case renders no self-shaped pair (%s)" % (self_shaped(rendered(g3)) or "-"),
             not self_shaped(rendered(g3)))

        write(tmp, "rows_bad/rulings.jsonl", "{not json\n")
        rc, out, err = run(chained, "pairs", "--rows-dir", os.path.join(tmp, "rows_bad"))
        case("pairs counts a corrupt rulings line in its summary", "unparseable" in out)

        plan = os.path.join(tmp, "plan.md")
        with open(plan, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("# Plan\n\n" + OTHER.replace("rows only", "rows only, every time") + "\n\n"
                     "The fixture README names each source commit for the reader.\n")
        text_groups = groups_of(repo, "--text", plan)
        case("--text pairs a plan sentence with its in-scope copy",
             any(any(m["path"].endswith("plan.md") for m in g["members"]) and holds([g], "lock file")
                 for g in text_groups))
        case("--text keeps only groups holding a plan unit", not holds(text_groups, "next reset"))
        case("silent: a plan sentence with no in-scope copy makes no group", not holds(text_groups, "README names"))
    finally:
        _rm(tmp)
    return _report(cases, skips)


def _report(cases, skips=()):
    failures = []
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
        if not ok:
            failures.append(label)
    for label in skips:
        print("SKIP %s" % label)
    print("\n%d/%d cases pass (%d skipped)" % (len(cases) - len(failures), len(cases), len(skips)))
    for f in failures:
        print("  FAIL " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
