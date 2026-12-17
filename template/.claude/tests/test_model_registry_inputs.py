#!/usr/bin/env python3
"""Proof for the registry's per-row `input` modalities and per-transport `imageRoute` fact.

Two separate facts, because they answer two questions a session choosing rows asks:
  input       which modalities the CATALOG says the model accepts (or an `inputGap` when the catalog
              does not list it -- unknown, never assumed text-only)
  imageRoute  whether OUR route to that row (the transport's launcher/client path) has been shown to
              deliver an image end to end

Fixtures plant on copies of the live registry, and every model name is DERIVED from it (an Anthropic
row with roles, a Go row the catalog says reads images, a Go row it says does not), so a roster or
catalog change never breaks the proof. The live cases assert the invariants a re-migration must keep,
never a value the catalog's growth changes.

Run: python3 .claude/tests/test_model_registry_inputs.py
"""
import contextlib
import copy
import io
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..", "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
import model_registry as mr  # noqa: E402
import provider_bands as pb  # noqa: E402

LIVE = mr.load()
GAP = {"reason": "no catalog entry for this id", "checked": "https://example.test/api.json",
       "asOf": "2026-11-05"}


def _types(entry):
    value = entry.get("input")
    return list(value) if isinstance(value, list) else None


def safe(fn):
    try:
        return bool(fn())
    except Exception:
        return False


def first(predicate, models=None):
    return next((m for m in (models if models is not None else LIVE["models"]) if predicate(m)), None)


GO_ROWS = [m for m in LIVE["models"] if m["transport"] == "go"]
ANTHRO = first(lambda m: m["transport"] == "anthropic" and m.get("roles"))
GO_IMAGE = (first(lambda m: "fanout" in (m.get("roles") or []) and "image" in (_types(m) or []), GO_ROWS)
            or first(lambda m: "image" in (_types(m) or []), GO_ROWS)
            or (GO_ROWS[0] if GO_ROWS else None))
GO_TEXT = (first(lambda m: _types(m) is not None and "image" not in _types(m), GO_ROWS)
           or (GO_ROWS[-1] if GO_ROWS else None))
OTHER = first(lambda m: m["transport"] != "go" and m.get("roles"))
VERIFIED = {"state": "verified", "verifiedAt": "2026-11-05", "row": GO_IMAGE["alias"],
            "probe": "python3 .claude/scripts/vision_probe.py --row " + GO_IMAGE["alias"],
            "evidence": ".claude/scratch/vision-probe/%s/vision-%s.md" % (GO_IMAGE["alias"], GO_IMAGE["alias"])}


def planted_row(**changes):
    """A live copy with `changes` applied to one callable Anthropic row, and that row."""
    data = copy.deepcopy(LIVE)
    row = next(m for m in data["models"] if m["id"] == ANTHRO["id"])
    row.update(changes)
    return data, row


def planted_transport(**changes):
    data = copy.deepcopy(LIVE)
    data["transports"]["go"].update(changes)
    return data


def err(fn):
    try:
        fn()
    except mr.RegistryError as exc:
        return str(exc)
    return ""


NOW = 1800000000


def planted_room(transport, _data=None):
    """Every plan has room, so the for-role row cases never read the machine's live capacity."""
    window = {"name": "seven_day", "usedPercent": 20, "resetsAt": NOW + 3 * 86400, "windowDurationMins": 10080,
              "pressure": 1.0, "band": "Cold"}
    return {"schemaVersion": 1, "transport": transport, "costModel": "plan-quota", "sourceKind": "live",
            "status": "available", "quota": {"windows": [window], "routingWindow": "seven_day",
                                             "bindingWindow": "seven_day", "routingBand": "Cold",
                                             "dispatchBand": "Cold"}}


def cli(argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = mr.main(argv)
    return code, out.getvalue()


def row_line(text, alias):
    return next((ln for ln in text.splitlines()
                 if ln.strip().startswith(alias + " ") or ln.strip().startswith(alias + "\t")), "")


def main():
    cases = []

    def case(label, ok):
        cases.append((label, bool(ok)))

    # ---- data invariants the migration must hold -------------------------------
    case("every shipped row states exactly one of input or inputGap",
         all(bool(m.get("input")) != bool(m.get("inputGap")) for m in LIVE["models"]))
    case("every shipped transport declares an imageRoute state",
         all(isinstance((t or {}).get("imageRoute"), dict)
             and (t["imageRoute"].get("state") in ("verified", "unverified"))
             for t in LIVE["transports"].values()))
    case("the shipped registry validates", mr._validate(copy.deepcopy(LIVE), "live") is None)

    # ---- per-row input --------------------------------------------------------
    data, row = planted_row(input=["text", "image"])
    case("a legal input list passes", mr._validate(data, "fixture") is None)
    data, row = planted_row(input=["image", "text", "pdf", "audio", "video"])
    case("every modality the catalog lists is legal",
         mr._validate(data, "fixture") is None)
    data, row = planted_row(input=["text", "hologram"])
    case("an unknown modality fails naming input",
         "input" in err(lambda: mr._validate(data, "fixture")))
    data, row = planted_row(input=[])
    case("an empty input list fails (a row that takes nothing cannot be dispatched)",
         "input" in err(lambda: mr._validate(data, "fixture")))
    data, row = planted_row(input=["text", "text"])
    case("a repeated modality fails",
         "input" in err(lambda: mr._validate(data, "fixture")))
    data, row = planted_row(input="text")
    case("input must be a list, not a string",
         "input" in err(lambda: mr._validate(data, "fixture")))
    data, row = planted_row(inputGap=dict(GAP))
    case("a gap INSTEAD of a list passes",
         row.pop("input", None) is not None and mr._validate(data, "fixture") is None)
    data, row = planted_row(inputGap=dict(GAP))
    case("carrying both input and inputGap fails naming inputGap",
         "inputGap" in err(lambda: mr._validate(data, "fixture")))
    data, row = planted_row(inputGap={"reason": "x"})
    row.pop("input", None)
    case("a malformed inputGap fails",
         "inputGap" in err(lambda: mr._validate(data, "fixture")))
    data, row = planted_row()
    row.pop("input", None)
    row.pop("inputGap", None)
    case("a row with neither input nor inputGap fails naming input",
         "input" in err(lambda: mr._validate(data, "fixture")))

    # ---- per-transport imageRoute --------------------------------------------
    data = planted_transport()
    data["transports"]["go"].pop("imageRoute", None)
    case("a transport with no imageRoute fails naming imageRoute",
         "imageRoute" in err(lambda: mr._validate(data, "fixture")))
    data = planted_transport(imageRoute={"state": "probably"})
    case("an unknown imageRoute state fails",
         "imageRoute" in err(lambda: mr._validate(data, "fixture")))
    data = planted_transport(imageRoute={"state": "verified"})
    case("a verified route without its evidence fields fails",
         "imageRoute" in err(lambda: mr._validate(data, "fixture")))
    data = planted_transport(imageRoute=dict(VERIFIED, row="nosuchrow"))
    case("a verified route naming a row that does not resolve fails",
         "imageRoute" in err(lambda: mr._validate(data, "fixture")))
    data = planted_transport(imageRoute=dict(VERIFIED, row=OTHER["id"]))
    case("a verified route naming a row on another transport fails",
         "imageRoute" in err(lambda: mr._validate(data, "fixture")))
    data = planted_transport(imageRoute=dict(VERIFIED, row=GO_TEXT["alias"]))
    case("a verified route whose evidence row cannot read images fails",
         "imageRoute" in err(lambda: mr._validate(data, "fixture")))
    data = planted_transport(imageRoute=dict(VERIFIED))
    case("a verified route with a resolvable image-capable row on that transport passes",
         mr._validate(data, "fixture") is None)
    data = planted_transport(imageRoute={"state": "unverified", "verifiedAt": "2026-11-05"})
    case("an unverified route carrying verification fields fails",
         "imageRoute" in err(lambda: mr._validate(data, "fixture")))
    data = planted_transport(imageRoute={"state": "unverified"})
    case("a bare unverified route passes", mr._validate(data, "fixture") is None)

    # ---- the accessors the renderers read ------------------------------------
    case("input_types returns the catalog list",
         safe(lambda: mr.input_types({"input": ["text", "image"]}) == ["text", "image"]))
    case("input_types returns None for a gap",
         safe(lambda: mr.input_types({"inputGap": dict(GAP)}) is None))
    case("input_types returns None when the field is absent",
         safe(lambda: mr.input_types({}) is None))
    case("image_route reads the transport fact",
         safe(lambda: (mr.image_route(GO_IMAGE, LIVE) or {}).get("state") == "verified"))
    case("...and an unverified transport reads unverified",
         safe(lambda: (mr.image_route(OTHER, LIVE) or {}).get("state") == "unverified"))
    case("image_route is None on an unstated transport",
         safe(lambda: mr.image_route({"transport": "nosuch"}, LIVE) is None))

    # ---- the recorded evidence ------------------------------------------------
    route = LIVE["transports"]["go"].get("imageRoute") or {}
    case("the go route records the vision probe as its evidence",
         route.get("state") == "verified" and "vision_probe.py" in str(route.get("probe"))
         and bool(str(route.get("evidence") or "").strip()))
    try:
        evidence_row = mr.resolve(route.get("row"), LIVE)
    except Exception:
        evidence_row = None
    case("...and that evidence row is a go row the catalog says reads images",
         evidence_row is not None and evidence_row["transport"] == "go"
         and "image" in (_types(evidence_row) or []))

    # ---- where rows are chosen ------------------------------------------------
    code, _ = cli(["for-role", "fanout", "--from", "anthropic"])
    text = pb.render_tier_table(pb.tier_table(["fanout"], "anthropic", data=LIVE, read=planted_room, now=NOW,
                                              draw=lambda *_a: {}))
    go_line = row_line(text, GO_IMAGE["alias"])
    anthropic = next((m for m in LIVE["models"]
                      if m["transport"] == "anthropic" and "fanout" in (m.get("roles") or [])), None)
    anthro_line = row_line(text, anthropic["alias"]) if anthropic else ""
    case("for-role exits 0", code == 0)
    case("for-role prints a go row's input types and verified image route",
         "input text,image" in go_line and "image route verified" in go_line)
    case("for-role prints an unverified route for an Anthropic row",
         "image route unverified" in anthro_line)

    case("model_registry.py --check accepts the shipped registry", mr._cmd_check([]) == 0)

    failed = [label for label, ok in cases if not ok]
    for label, ok in cases:
        print("%-4s %s" % ("ok" if ok else "FAIL", label))
    print("\n%d/%d cases pass" % (len(cases) - len(failed), len(cases)))
    for label in failed:
        print("  FAIL " + label)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
