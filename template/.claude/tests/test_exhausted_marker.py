"""exhausted_marker: the one reader of the sidecar usage-limit marker files."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import exhausted_marker as em  # noqa: E402


def test_dir_env_then_home_default(monkeypatch, tmp_path):
    monkeypatch.setenv("SIDECAR_EXHAUSTED_DIR", str(tmp_path))
    assert em.exhausted_dir() == tmp_path
    monkeypatch.delenv("SIDECAR_EXHAUSTED_DIR")
    assert em.exhausted_dir() == Path.home() / ".claude" / "sidecar-exhausted"


def test_transport_and_member_paths(monkeypatch, tmp_path):
    monkeypatch.setenv("SIDECAR_EXHAUSTED_DIR", str(tmp_path))
    assert em.marker_path("codex") == tmp_path / "codex.json"
    assert em.marker_path("opencode-cli", "m1") == tmp_path / "members" / "opencode-cli" / "m1.json"


def _cap(observed, *used, **more):
    return {"status": "available", "observedAt": observed,
            "quota": {"windows": [{"name": f"w{i}", "usedPercent": u} for i, u in enumerate(used)]}, **more}


def test_a_later_reading_with_room_supersedes_the_marker():
    marker = {"writtenAt": 1795118038}
    assert em.superseded(marker, _cap("2026-11-19T20:02:16Z", 0, 0))


def test_the_marker_holds_without_proof_of_a_lifted_limit():
    marker = {"writtenAt": 1795118038}
    assert not em.superseded(marker, _cap("2026-11-19T19:00:00Z", 0, 0))      # read before the stop
    assert not em.superseded(marker, _cap("2026-11-19T20:02:16Z", 100, 0))    # a window still full
    assert not em.superseded(marker, _cap("2026-11-19T20:02:16Z"))            # no windows
    assert not em.superseded(marker, None)                                    # no reading
    assert not em.superseded(marker, _cap("2026-11-19T20:02:16Z", 98, status="dispatch-floor"))
    assert not em.superseded(marker, _cap("2026-11-19T20:02:16Z", 0, liveFailure={"kind": "rate-limited"}))
    assert not em.superseded({"writtenAt": 1795118038, "reason": "auth"}, _cap("2026-11-19T20:02:16Z", 0))


def test_a_marker_holds_its_plan_whatever_the_meter_can_say(monkeypatch, tmp_path):
    """A plan at its dispatch floor, one never read and one whose read fails: launch and placement both drop it."""
    import provider_bands
    import provider_capacity
    monkeypatch.setenv("SIDECAR_EXHAUSTED_DIR", str(tmp_path))
    now = 1795118038
    floor = _cap("2026-11-19T20:02:16Z", 98, status="dispatch-floor")

    def unreadable(*_args, **_kw):
        raise provider_capacity.CapacityError("planted: rate limited")

    monkeypatch.setattr(provider_capacity, "reading", unreadable)
    monkeypatch.setattr(provider_capacity, "cached", lambda _plan: floor)
    em.mark("codex", label="job", now=now)
    assert em.refusal("codex", now=now + 60)
    data = {"transports": {"codex": {"costModel": "plan-quota"}}}
    for read in (unreadable, lambda *_: None, lambda *_: floor):
        row = provider_bands.plan_room("codex", data, read, now + 60)
        assert "usage-limit marker" in row["why"] and not row.get("stale")
    em.marker_path("codex").unlink()
    em.mark("codex", label="job", reason="auth", now=now)
    assert "login" in provider_bands.plan_room("codex", data, lambda *_: None, now + 60)["why"]


def test_read_returns_dict_or_none(monkeypatch, tmp_path):
    monkeypatch.setenv("SIDECAR_EXHAUSTED_DIR", str(tmp_path))
    assert em.read("codex") is None
    (tmp_path / "codex.json").write_text(json.dumps({"expiresAt": 5}), encoding="utf-8")
    assert em.read("codex") == {"expiresAt": 5}
    (tmp_path / "codex.json").write_text("[1]", encoding="utf-8")
    assert em.read("codex") is None
    (tmp_path / "codex.json").write_text("{bad", encoding="utf-8")
    assert em.read("codex") is None
