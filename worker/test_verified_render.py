"""The renderer must consume the exact bytes that passed the final audit."""
from __future__ import annotations

import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest


class Done:
    returncode = 0
    stdout = ""
    stderr = ""


def final_quote():
    return {
        "_batch": "c-test.json",
        "_streamer": "tester",
        "_auditedPostingDigest": "a" * 64,
        "verbatimQuote": "audited",
        "tweetDraft": '🎙️ tester on the test:\n\n"audited"',
        "sourceCredit": "",
        "streamCredit": "",
    }


def test_render_uses_audited_bytes_even_if_source_changes(tmp_path, monkeypatch):
    spec = importlib.util.find_spec("verified_render")
    assert spec is not None, "verified_render module is required"
    verified_render = importlib.import_module("verified_render")

    source = tmp_path / "enriched.json"
    destination = tmp_path / "deck.html"
    audited = b'{"quotes":[{"tweetDraft":"audited"}]}\n'
    source.write_bytes(audited)
    rendered_inputs: list[bytes] = []

    def audited_payload(path, *, transcripts=()):
        assert not transcripts
        assert Path(path) == source
        source.write_bytes(b'{"quotes":[{"tweetDraft":"replaced"}]}\n')
        return {"quotes": [final_quote()]}, set(), audited

    def fake_run(argv, **_kwargs):
        snapshot = Path(argv[2])
        rendered_inputs.append(snapshot.read_bytes())
        output = Path(argv[argv.index("--out") + 1])
        output.write_text('<article class="card"></article>', encoding="utf-8")
        return Done()

    monkeypatch.setattr(verified_render, "_audited_payload", audited_payload)
    monkeypatch.setattr(verified_render.subprocess, "run", fake_run)

    assert verified_render.render_verified(source, destination, []) is True
    assert rendered_inputs == [audited]
    assert 'class="card"' in destination.read_text(encoding="utf-8")


def test_verified_render_forwards_external_transcripts(tmp_path, monkeypatch):
    verified_render = importlib.import_module("verified_render")
    source = tmp_path / "enriched.json"
    source.write_text('{"quotes": [{}]}', encoding="utf-8")
    destination = tmp_path / "deck.html"
    transcript = tmp_path / "n-stream.json"
    transcript.write_text('{"segments": []}', encoding="utf-8")
    seen = []

    def audited_payload(path, *, transcripts=()):
        seen.extend(transcripts)
        return {"quotes": [final_quote()]}, set(), source.read_bytes()

    def render(argv, **kwargs):
        Path(argv[argv.index("--out") + 1]).write_text(
            '<article class="card"></article>', encoding="utf-8")
        return Done()

    monkeypatch.setattr(verified_render, "_audited_payload", audited_payload)
    monkeypatch.setattr(verified_render.subprocess, "run", render)

    assert verified_render.render_verified(
        source,
        destination,
        transcript_paths=[transcript],
    )
    assert seen == [transcript]


def test_explicit_source_transcripts_take_precedence_over_glob_fallback(
    tmp_path, monkeypatch
):
    verified_render = importlib.import_module("verified_render")
    source = tmp_path / "enriched.json"
    source.write_text('{"quotes": []}', encoding="utf-8")
    destination = tmp_path / "deck.html"
    explicit = tmp_path / "source-batch.json"
    explicit.write_text("{}", encoding="utf-8")
    fallback = tmp_path / "n-fallback.json"
    fallback.write_text("{}", encoding="utf-8")
    seen = []

    def render(source_path, destination_path, render_args=None, transcript_paths=(), **kwargs):
        seen.extend(transcript_paths)
        return True

    monkeypatch.setattr(verified_render, "render_verified", render)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "verified_render.py",
            str(source),
            "--out",
            str(destination),
            "--transcript",
            str(explicit),
            "--transcripts-glob",
            str(tmp_path / "n-*.json"),
        ],
    )

    assert verified_render.main() == 0
    assert seen == [explicit]


def test_final_renderer_rejects_legacy_without_provenance(tmp_path, monkeypatch):
    verified_render = importlib.import_module("verified_render")
    source = tmp_path / "legacy.json"
    source.write_text('{"quotes": [{}]}', encoding="utf-8")
    destination = tmp_path / "deck.html"

    monkeypatch.setattr(
        verified_render,
        "_audited_payload",
        lambda path, **kwargs: ({"quotes": [{}]}, set(), source.read_bytes()),
    )

    def render(argv, **kwargs):
        Path(argv[argv.index("--out") + 1]).write_text(
            '<article class="card"></article>', encoding="utf-8")
        return Done()

    monkeypatch.setattr(verified_render.subprocess, "run", render)

    assert not verified_render.render_verified(source, destination)
    assert not destination.exists()


def test_empty_filtered_render_preserves_previous_deck(tmp_path, monkeypatch):
    verified_render = importlib.import_module("verified_render")
    source = tmp_path / "enriched.json"
    source.write_text('{"quotes": [{}]}', encoding="utf-8")
    destination = tmp_path / "deck.html"
    destination.write_text("last-known-good", encoding="utf-8")

    monkeypatch.setattr(
        verified_render,
        "_audited_payload",
        lambda path, **kwargs: (
            {"quotes": [final_quote()]}, set(), source.read_bytes()),
    )

    def render_empty(argv, **kwargs):
        Path(argv[argv.index("--out") + 1]).write_text(
            "<html><body>no cards</body></html>", encoding="utf-8")
        return Done()

    monkeypatch.setattr(verified_render.subprocess, "run", render_empty)

    assert not verified_render.render_verified(source, destination)
    assert destination.read_text(encoding="utf-8") == "last-known-good"


# One rejected card used to fail the whole render. On 20 September a doubled
# byline failed 65 of 81 cards and the other 16 verified cards were never
# built: George woke up to no deck. The rejects are dropped now, and what
# survives is audited AGAIN as its own snapshot before anything is rendered.

def test_rejected_cards_are_dropped_and_the_rest_still_render(tmp_path, monkeypatch):
    verified_render = importlib.import_module("verified_render")
    source = tmp_path / "enriched.json"
    destination = tmp_path / "deck.html"
    good = dict(final_quote(), _streamer="trent")
    bad = dict(final_quote(), _streamer="coachmini",
               tweetDraft='🎙️ Coach Mini Mini 🇬🇧 on x:\n\n"doubled"')
    source.write_text(
        json.dumps({"quotes": [bad, good], "deck": "sep20"}), encoding="utf-8")
    audits: list[dict] = []

    def audited_payload(path, *, transcripts=()):
        payload = Path(path).read_bytes()
        data = json.loads(payload)
        audits.append(data)
        failed = {index for index, quote in enumerate(data["quotes"], 1)
                  if "Mini Mini" in quote["tweetDraft"]}
        return data, failed, payload

    rendered: list[bytes] = []

    def render(argv, **kwargs):
        rendered.append(Path(argv[2]).read_bytes())
        Path(argv[argv.index("--out") + 1]).write_text(
            '<article class="card"></article>', encoding="utf-8")
        return Done()

    monkeypatch.setattr(verified_render, "_audited_payload", audited_payload)
    monkeypatch.setattr(verified_render.subprocess, "run", render)

    assert verified_render.render_verified(source, destination) is True
    # The surviving card was audited a second time, on its own bytes.
    assert len(audits) == 2
    assert [q["_streamer"] for q in audits[1]["quotes"]] == ["trent"]
    # And those exact re-audited bytes are what the renderer was handed.
    assert json.loads(rendered[0])["quotes"] == audits[1]["quotes"]
    assert json.loads(rendered[0])["deck"] == "sep20", "the deck keeps its metadata"


def test_a_pruned_deck_that_still_fails_is_refused(tmp_path, monkeypatch):
    """Dropping cards must never become a way to render unaudited bytes."""
    verified_render = importlib.import_module("verified_render")
    source = tmp_path / "enriched.json"
    destination = tmp_path / "deck.html"
    source.write_text(
        json.dumps({"quotes": [final_quote(), final_quote()]}), encoding="utf-8")

    def always_one_failure(path, *, transcripts=()):
        payload = Path(path).read_bytes()
        return json.loads(payload), {1}, payload

    monkeypatch.setattr(verified_render, "_audited_payload", always_one_failure)
    monkeypatch.setattr(
        verified_render.subprocess, "run",
        lambda *a, **k: pytest.fail("nothing may be rendered"))

    assert verified_render.render_verified(source, destination) is False
    assert not destination.exists()


def test_every_card_rejected_renders_nothing(tmp_path, monkeypatch):
    verified_render = importlib.import_module("verified_render")
    source = tmp_path / "enriched.json"
    destination = tmp_path / "deck.html"
    source.write_text(json.dumps({"quotes": [final_quote()]}), encoding="utf-8")

    monkeypatch.setattr(
        verified_render, "_audited_payload",
        lambda path, **kwargs: (
            json.loads(Path(path).read_bytes()), {1}, Path(path).read_bytes()))
    monkeypatch.setattr(
        verified_render.subprocess, "run",
        lambda *a, **k: pytest.fail("nothing may be rendered"))

    assert verified_render.render_verified(source, destination) is False
