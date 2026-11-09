"""The clip-lane filter switch must be off unless someone turns it on."""
import pipeline


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("VQD_CLIP_GATES", raising=False)
    assert not pipeline.clip_gates_relaxed("CURATED CLIP TOPIC: FNS on rosters")


def test_on_for_clips_only(monkeypatch):
    monkeypatch.setenv("VQD_CLIP_GATES", "relaxed")
    assert pipeline.clip_gates_relaxed("CURATED CLIP TOPIC: FNS on rosters")
    assert not pipeline.clip_gates_relaxed("RANK 1 GRIND")
    assert not pipeline.clip_gates_relaxed(None)


def test_dense_includes_the_filters(monkeypatch):
    monkeypatch.setenv("VQD_CLIP_GATES", "dense")
    assert pipeline.clip_gates_relaxed("CURATED CLIP TOPIC: FNS on rosters")
