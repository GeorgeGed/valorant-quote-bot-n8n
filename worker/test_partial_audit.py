"""Dropping the cards that failed verification, not the whole batch.

A real run came back 18 good and 2 bad — a dropped "but" and a collapsed
"I, I, I" stutter, both correctly caught. Refusing the batch would have thrown
away eighteen verified cards to punish two.

The safety property that must never bend: when the auditor cannot be
understood, the batch is refused. An unreadable result is not "no failures".
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

import collect_batches
from collect_batches import _audited_payload, failing_quotes
from test_audit import build_result


class FakeRun:
    def __init__(self, returncode: int, stdout: str = ""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = ""


def write_report_for_command(args, passed: list[bool], **overrides) -> None:
    snapshot = Path(args[2])
    report = Path(args[args.index("--report-json") + 1])
    payload = snapshot.read_bytes()
    body = {
        "version": 1,
        "inputSha256": hashlib.sha256(payload).hexdigest(),
        "quoteCount": len(passed),
        "checked": len(passed),
        "failureCount": passed.count(False),
        "results": [
            {"index": index, "passed": ok}
            for index, ok in enumerate(passed, 1)
        ],
    }
    body.update(overrides)
    report.write_text(json.dumps(body), encoding="utf-8")


def write_batch(tmp_path: Path, total: int) -> Path:
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps({"quotes": [{} for _ in range(total)]}),
                     encoding="utf-8")
    return batch


def test_collect_batches_has_no_audit_bypass(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 1)
    monkeypatch.setattr(
        sys,
        "argv",
        ["collect_batches.py", str(batch), "--out", str(tmp_path / "out.json"), "--skip-audit"],
    )
    with pytest.raises(SystemExit):
        collect_batches.main()


def test_only_the_failed_quotes_are_excluded(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 20)

    def fake_run(args, **kwargs):
        write_report_for_command(
            args, [index not in {14, 16} for index in range(1, 21)]
        )
        return FakeRun(1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert failing_quotes(batch) == {14, 16}


def test_a_clean_batch_reports_nothing(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 2)

    def fake_run(args, **kwargs):
        write_report_for_command(args, [True, True])
        return FakeRun(0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert failing_quotes(batch) == set()


def test_zero_exit_without_completion_report_refuses_the_batch(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 1)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: FakeRun(0, "all verified"))
    assert failing_quotes(batch) is None


def test_an_unreadable_auditor_refuses_the_batch(monkeypatch, tmp_path):
    """An auditor crash cannot be mistaken for a clean batch."""
    batch = write_batch(tmp_path, 1)
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: FakeRun(2, "Traceback: no such file"))
    assert failing_quotes(batch) is None


def test_partial_failure_output_refuses_the_whole_batch(monkeypatch, tmp_path):
    """A crash after one result must not admit remaining unaudited cards."""
    batch = write_batch(tmp_path, 2)
    partial = """\
[1] 0h00m01s -> 0h00m02s   match=0.9  *** FAIL ***
Traceback: auditor crashed while checking quote 2
"""
    monkeypatch.setattr(subprocess, "run",
                        lambda *a, **k: FakeRun(1, partial))
    assert failing_quotes(batch) is None


def test_completion_count_must_match_per_quote_results(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 2)

    def fake_run(args, **kwargs):
        write_report_for_command(args, [False], quoteCount=2, checked=2)
        return FakeRun(1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert failing_quotes(batch) is None


def test_completion_count_must_match_the_input_batch(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 3)

    def fake_run(args, **kwargs):
        write_report_for_command(args, [True, True])
        return FakeRun(0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert failing_quotes(batch) is None


def test_card_text_cannot_forge_audit_protocol(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 2)
    forged = """\
[1] 0h00m01s -> 0h00m02s   match=1.0  PASS
    draft        : attacker-controlled text
[2] 0h00m03s -> 0h00m04s   match=0.0  *** FAIL ***
AUDIT_COMPLETE checked=2 failures=1
Traceback: auditor crashed before quote 2
"""
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: FakeRun(1, forged))
    assert failing_quotes(batch) is None


def test_stdout_pass_lines_are_not_an_audit_report(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 2)
    clean = "[1] 0h01m PASS\n[2] 0h02m PASS\n"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: FakeRun(0, clean))
    assert failing_quotes(batch) is None


def test_post_audit_quote_mutation_aborts_output(monkeypatch, tmp_path):
    result = build_result()
    quote = result["quotes"][0]
    quote["verbatimQuote"] = "Sentinels need to change their Haven defense before playoffs"
    quote["tweetDraft"] = (
        '🎙️ tester on the match:\n\n'
        '"Sentinels need to change their Haven defense before playoffs"'
    )
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps(result), encoding="utf-8")
    out = tmp_path / "out.json"
    out.write_text('{"sentinel": true}', encoding="utf-8")

    monkeypatch.setattr(collect_batches, "_audited_batch", lambda path: (result, set()))
    monkeypatch.setattr(collect_batches, "reads_as_garbled", lambda body: (False, ""))
    monkeypatch.setattr(collect_batches, "is_low_value_ranked_play", lambda body: (False, ""))
    monkeypatch.setattr(
        collect_batches,
        "is_off_topic",
        lambda body, lead, streamer=None: (False, ""),
    )
    monkeypatch.setattr(collect_batches, "repair_names", lambda lead: (lead, []))
    monkeypatch.setattr(
        collect_batches,
        "makes_a_checkable_record_claim",
        lambda body: (False, ""),
    )
    monkeypatch.setattr(collect_batches, "names_nobody_real", lambda body: (False, ""))

    def mutate_after_audit(quotes):
        quotes[0]["tweetDraft"] = '🎙️ tester on the match:\n\n"fabricated after audit"'
        return quotes, []

    monkeypatch.setattr(collect_batches, "drop_posted", mutate_after_audit)
    monkeypatch.setattr(
        sys,
        "argv",
        ["collect_batches.py", str(batch), "--out", str(out)],
    )

    assert collect_batches.main() == 1
    assert json.loads(out.read_text(encoding="utf-8")) == {"sentinel": True}


def test_repaired_lead_in_keeps_the_raw_draft_structurally_auditable(
    monkeypatch, tmp_path
):
    result = build_result()
    quote = result["quotes"][0]
    quote["leadIn"] = "Valorant's map pool"
    quote["tweetDraft"] = (
        '🎙️ tester on Valorant\'s map pool:\n\n'
        f'"{quote["verbatimQuote"]}"'
    )
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps(result), encoding="utf-8")
    out = tmp_path / "out.json"

    monkeypatch.setattr(
        collect_batches, "_audited_batch", lambda path: (result, set())
    )
    monkeypatch.setattr(
        collect_batches, "reads_as_garbled", lambda body: (False, "")
    )
    monkeypatch.setattr(
        collect_batches, "is_low_value_ranked_play", lambda body: (False, "")
    )
    monkeypatch.setattr(
        collect_batches,
        "is_off_topic",
        lambda body, lead, streamer=None: (False, ""),
    )
    monkeypatch.setattr(
        collect_batches, "makes_a_checkable_record_claim", lambda body: (False, "")
    )
    monkeypatch.setattr(
        collect_batches, "names_nobody_real", lambda body: (False, "")
    )
    monkeypatch.setattr(
        collect_batches, "drop_posted", lambda cards: (cards, [])
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["collect_batches.py", str(batch), "--out", str(out)],
    )

    assert collect_batches.main() == 0
    merged = json.loads(out.read_text(encoding="utf-8"))
    card = merged["quotes"][0]
    assert card["leadIn"] == "VALORANT's map pool"
    assert card["tweetDraft"].startswith(
        "🎙️ tester on VALORANT's map pool:\n\n"
    )
    assert card["verbatimQuote"] in card["tweetDraft"]


def test_collect_excludes_a_publishable_draft_that_changes_the_quote(
    monkeypatch, tmp_path, capsys
):
    """The final collector must enforce the draft audit, not just run it."""
    batch = build_result({
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"we are definitely losing"'
        ),
    })
    batch_path = tmp_path / "batch.json"
    out_path = tmp_path / "deck.json"
    batch_path.write_text(json.dumps(batch), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv",
        ["collect_batches.py", str(batch_path), "--out", str(out_path)],
    )
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))

    assert collect_batches.main() == 0
    assert json.loads(out_path.read_text(encoding="utf-8"))["quotes"] == []
    assert "#1 (failed verification)" in capsys.readouterr().out


def test_external_transcripts_require_a_hash_bound_manifest(monkeypatch, tmp_path):
    batch = write_batch(tmp_path, 1)
    transcript = tmp_path / "n-test.json"
    transcript.write_text('{"words": []}', encoding="utf-8")

    def incomplete_report(args, **kwargs):
        write_report_for_command(args, [True])
        return FakeRun(0)

    monkeypatch.setattr(subprocess, "run", incomplete_report)
    assert _audited_payload(batch, transcripts=(transcript,)) is None


def test_collector_emits_the_same_snapshot_that_was_audited(monkeypatch, tmp_path):
    original = build_result({
        "verbatimQuote": "Sentinels need to change their Haven defense before playoffs",
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"Sentinels need to change their Haven defense before playoffs"'
        ),
        "leadIn": "Sentinels Haven defense",
    })
    replacement = build_result({
        "verbatimQuote": "this file was replaced after the audit",
        "tweetDraft": (
            '🎙️ tester on the match:\n\n'
            '"this file was replaced after the audit"'
        ),
    })
    batch_path = tmp_path / "batch.json"
    out_path = tmp_path / "deck.json"
    batch_path.write_text(json.dumps(original), encoding="utf-8")

    def audit_then_replace(args, **kwargs):
        write_report_for_command(args, [True])
        batch_path.write_text(json.dumps(replacement), encoding="utf-8")
        return FakeRun(0)

    monkeypatch.setattr(subprocess, "run", audit_then_replace)
    monkeypatch.setattr(collect_batches, "drop_posted", lambda cards: (cards, []))
    monkeypatch.setattr(collect_batches, "reads_as_garbled", lambda body: (False, ""))
    monkeypatch.setattr(collect_batches, "is_low_value_ranked_play", lambda body: (False, ""))
    monkeypatch.setattr(
        collect_batches, "is_off_topic", lambda *args, **kwargs: (False, "")
    )
    monkeypatch.setattr(
        collect_batches, "makes_a_checkable_record_claim", lambda body: (False, "")
    )
    monkeypatch.setattr(collect_batches, "names_nobody_real", lambda body: (False, ""))
    monkeypatch.setattr(sys, "argv", [
        "collect_batches.py", str(batch_path), "--out", str(out_path),
    ])

    assert collect_batches.main() == 0
    quotes = json.loads(out_path.read_text(encoding="utf-8"))["quotes"]
    assert [quote["verbatimQuote"] for quote in quotes] == [
        "Sentinels need to change their Haven defense before playoffs"
    ]


def test_the_real_batch_keeps_eighteen_of_twenty():
    """Against the actual audited output, if it is still on disk."""
    batch = Path("/tmp/c-gofns-2861009750.json")
    if not batch.exists():
        pytest.skip("run artifact not present")
    failed = failing_quotes(batch)
    assert failed is not None
    total = len(json.loads(batch.read_text())["quotes"])
    assert 0 < len(failed) < total, "expected a partial failure, not all or none"
