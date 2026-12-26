"""board/morning.py: the one command the unattended morning refresh may run."""
import importlib.util
import json
import subprocess
import time
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("morning", Path(__file__).with_name("morning.py"))
morning = importlib.util.module_from_spec(spec)
spec.loader.exec_module(morning)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(morning, "HOME", tmp_path)
    monkeypatch.setattr(morning, "PUB", tmp_path / "pub")
    monkeypatch.setattr(morning, "STATE", tmp_path / "morning")
    monkeypatch.setattr(morning, "STATUS", tmp_path / "morning" / "status.json")
    monkeypatch.setattr(morning, "MARKER", tmp_path / "published-date.txt")
    monkeypatch.setattr(morning, "PUBLISHED", tmp_path / "published-state.json")

    def offline():
        raise OSError("tests never read the real latest.json")
    monkeypatch.setattr(morning, "latest_deck", offline)
    return tmp_path


def test_publish_steps_put_removals_first_and_cap_them():
    # First, so no version holds yesterday's photos and today's at once (511-file cap).
    plan = {"batches": [["img/a.jpg"], ["img/b.jpg"]], "remove": [f"img/old{i}.jpg" for i in range(250)]}
    steps = morning.publish_steps(plan)
    assert [len(s) for s in steps[:2]] == [200, 50]
    assert all(v is None for s in steps[:2] for v in s.values())
    assert steps[2] == {"img/a.jpg": "img/a.jpg"} and steps[3] == {"img/b.jpg": "img/b.jpg"}


def test_no_version_holds_more_than_todays_photos_plus_the_page():
    before = {f"img/c{i:03d}-0.jpg" for i in range(300)} | {f"img/yt-old{i}-0.jpg" for i in range(120)}
    now = sorted({f"img/c{i:03d}-0.jpg" for i in range(250)} | {f"img/yt-new{i}-0.jpg" for i in range(150)})
    plan = {"batches": [now[:200], now[200:]], "remove": sorted(before - set(now))}
    version, peak = set(before), len(before)
    for step in morning.publish_steps(plan):
        for path, src in step.items():
            (version.add if src else version.discard)(path)
        peak = max(peak, len(version))
    assert version == set(now)
    assert peak == max(len(before), len(now))


def test_publish_steps_always_publishes_the_page_once():
    assert morning.publish_steps({"batches": [], "remove": []}) == [{}]


def test_candidates_give_whole_text_and_skip_words_that_are_never_names():
    rows = [{"n": 24, "speaker": "tenz", "subjects": ["TenZ", "Neon"], "text": "I think Terka on  Neon is the best",
             "notes": ["'Terka' is not in roster.json", "'Neon' is not in roster.json", "'Open' is not in roster.json"]},
            {"n": 25, "speaker": "x", "text": "Open Qualifier", "notes": ["'Open' is not in roster.json"]}]
    out = morning.candidates(rows)
    assert out == [{"n": 24, "speaker": "tenz", "words": ["Terka"], "subjects": ["TenZ", "Neon"],
                    "text": "I think Terka on Neon is the best"}]


def test_last_try_says_the_deck_never_arrived(monkeypatch):
    monkeypatch.setattr(morning, "now", lambda: "10:40")
    assert "never arrived" in morning.not_ready("2026-11-13", "x")
    monkeypatch.setattr(morning, "now", lambda: "07:05")
    assert "next run will try again" in morning.not_ready("2026-11-13")


def test_stamp_records_what_is_now_on_the_page(home):
    morning.save_status(state="ready")
    (home / "manifest.json").write_text('["img/c001-0.jpg"]')
    morning.cmd_stamp()
    assert (home / "published-manifest.json").read_text() == '["img/c001-0.jpg"]'


def test_names_that_match_nothing_do_not_ask_for_a_publish(home, monkeypatch, capsys):
    monkeypatch.setattr(morning, "roster", lambda: {})

    class R:
        returncode, stdout, stderr = 0, "", ""

    calls = []
    monkeypatch.setattr(morning.subprocess, "run", lambda args, **kw: calls.append(args) or R())
    assert morning.cmd_names('[{"n":1,"was":"Zzz","now":"Derke","flag":""}]') == 0
    assert "NO REPAIR APPLIED" in capsys.readouterr().out and len(calls) == 1


def test_stamp_refuses_without_a_finished_prep(home):
    assert morning.cmd_stamp() == 1
    assert not morning.MARKER.exists()


def test_stamp_after_prep_marks_today(home):
    morning.save_status(state="ready")
    assert morning.cmd_stamp() == 0
    assert morning.MARKER.read_text().strip() == morning.today()
    assert morning.published_today()


def test_check_stops_when_already_published(home, capsys):
    morning.MARKER.write_text(morning.today())
    morning.cmd_check()
    assert "ALREADY PUBLISHED TODAY" in capsys.readouterr().out


def test_check_says_deck_not_ready_for_yesterdays_deck(home, capsys, monkeypatch):
    monkeypatch.setattr(morning, "latest_deck", lambda: {"date": "2000-01-01", "built_at": "x"})
    morning.cmd_check()
    assert "not out yet" in capsys.readouterr().out


def test_check_survives_the_network_being_down(home, capsys, monkeypatch):
    def boom():
        raise OSError("no route")
    monkeypatch.setattr(morning, "latest_deck", boom)
    assert morning.cmd_check() == 0
    assert "next run will try again" in capsys.readouterr().out


def test_names_drops_a_flag_no_verified_roster_entry_carries(home, monkeypatch, capsys):
    monkeypatch.setattr(morning, "roster", lambda: {"derke": {"flag": "🇫🇮", "_file": "x"}})
    calls = []

    class R:
        returncode, stdout, stderr = 0, "#1: Terka -> Derke x1", ""

    monkeypatch.setattr(morning.subprocess, "run", lambda args, **kw: calls.append(args) or R())
    fixes = [{"n": 1, "was": "Terka", "now": "Derke", "flag": "🇫🇮"},
             {"n": 2, "was": "Kron", "now": "Chronicle", "flag": "🇷🇺"}]
    assert morning.cmd_names(json.dumps(fixes, ensure_ascii=False)) == 0
    written = json.loads((home / "morning" / f"names-{morning.today()}.json").read_text())
    assert written[0]["flag"] == "🇫🇮" and written[1]["flag"] == ""
    assert "Chronicle: flag 🇷🇺 dropped" in capsys.readouterr().out
    assert "apply_names.py" in calls[0][1] and calls[1][1:] == ["board/refresh.py", "--no-fetch"]


def test_names_rejects_malformed_input(home):
    assert morning.cmd_names("not json") == 2
    assert morning.cmd_names('[{"n":"24","was":"a","now":"b"}]') == 2


def test_infobox_reads_player_fields():
    text = "{{Infobox player\n|id=Derke\n|name=Nikita\n|country=Finland\n|team=[[Fnatic]]\n}}"
    box = morning.infobox(text)
    assert box == {"kind": "player", "id": "Derke", "name": "Nikita", "country": "Finland", "team": "Fnatic"}


def test_publish_calls_name_every_file_by_its_served_path_and_send_the_page_last():
    """3 Dec 2026: the Artifact tool became claude-artifacts publish_files ({as, path} + remove)."""
    plan = {"batches": [["img/p1203-00.jpg"], ["img/p1203-01.jpg"]], "remove": ["img/p1202-00.jpg"]}
    calls = morning.publish_calls(morning.publish_steps(plan))
    pub = str(morning.PUB)
    assert calls[0] == {"files": [], "remove": ["img/p1202-00.jpg"]}
    assert calls[1] == {"files": [{"as": "img/p1203-00.jpg", "path": pub + "/img/p1203-00.jpg"}], "remove": []}
    assert calls[2]["files"][-1] == {"as": "index.html", "path": pub + "/quote-desk.html"}
    assert [f for c in calls[:-1] for f in c["files"] if f["as"] == "index.html"] == []


def test_publish_calls_with_nothing_to_change_still_send_the_page():
    assert morning.publish_calls(morning.publish_steps({"batches": [], "remove": []})) == [
        {"files": [{"as": "index.html", "path": str(morning.PUB / "quote-desk.html")}], "remove": []}]


def test_prep_output_passes_the_unattended_guard():
    """Whatever prep prints must be exactly what the guard hook lets through."""
    import importlib.util
    guard_path = Path.home() / ".claude" / "hooks" / "unattended_guard.py"
    if not guard_path.exists():
        pytest.skip("guard hook not installed on this machine")
    spec = importlib.util.spec_from_file_location("guard", guard_path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    plan = {"batches": [["img/p1203-00.jpg", "img/p1203-01.jpg"]], "remove": ["img/p1202-00.jpg"]}
    for call in morning.publish_calls(morning.publish_steps(plan)):
        inp = {"slug": morning.SLUG, "base_version": "v1", "files": call["files"]}
        if call["remove"]:
            inp["remove"] = call["remove"]
        assert guard.claude_artifacts_ok("mcp__claude-artifacts__publish_files", inp)


# ---------------------------------------------------------- same-day top-ups (20 Dec 2026)

def _published(home, fingerprint="deck.html:1:aaa", seen=()):
    morning.MARKER.write_text(morning.today())
    morning.save_published({"date": morning.today(), "at": "07:48", "fingerprint": fingerprint,
                            "cards": 115, "seen": list(seen)})


def test_check_says_top_up_when_todays_deck_was_rebuilt(home, capsys, monkeypatch):
    _published(home)
    monkeypatch.setattr(morning, "latest_deck", lambda: {"date": morning.today(), "cards": 160,
                                                          "built_at": "18:40", "fingerprint": "deck.html:2:bbb"})
    assert morning.cmd_check() == 0
    out = capsys.readouterr().out
    assert out.startswith("TOP-UP.") and "after the 07:48 publish" in out and "morning prep" in out


def test_check_stops_when_the_deck_is_the_one_already_up(home, capsys, monkeypatch):
    _published(home)
    monkeypatch.setattr(morning, "latest_deck", lambda: {"date": morning.today(), "fingerprint": "deck.html:1:aaa"})
    morning.cmd_check()
    assert "ALREADY PUBLISHED TODAY" in capsys.readouterr().out


def test_a_rebuild_with_nothing_new_is_checked_once(home, capsys, monkeypatch):
    _published(home, seen=["deck.html:2:bbb"])
    monkeypatch.setattr(morning, "latest_deck", lambda: {"date": morning.today(), "fingerprint": "deck.html:2:bbb"})
    morning.cmd_check()
    assert "ALREADY PUBLISHED TODAY" in capsys.readouterr().out


def test_before_the_first_new_stamp_the_mornings_fetch_is_the_page(home, capsys, monkeypatch):
    # 20 Dec 2026: the morning publish predates published-state.json.
    morning.MARKER.write_text(morning.today())
    (home / "latest.json").write_text(json.dumps({"date": morning.today(), "fingerprint": "deck.html:1:aaa"}))
    morning.save_status(state="ready", finished="07:48", cards=115)
    monkeypatch.setattr(morning, "latest_deck", lambda: {"date": morning.today(), "fingerprint": "deck.html:1:aaa"})
    morning.cmd_check()
    assert "ALREADY PUBLISHED TODAY" in capsys.readouterr().out
    monkeypatch.setattr(morning, "latest_deck", lambda: {"date": morning.today(), "fingerprint": "deck.html:2:bbb"})
    morning.cmd_check()
    assert "TOP-UP" in capsys.readouterr().out


def test_stamp_records_the_fingerprint_and_the_rows_on_the_page(home):
    morning.save_status(state="ready")
    (home / "latest.json").write_text(json.dumps({"date": morning.today(), "fingerprint": "deck.html:2:bbb"}))
    (home / "desk-data.json").write_text(json.dumps([{"n": 1}, {"n": 2}]))
    assert morning.cmd_stamp() == 0
    st = json.loads(morning.PUBLISHED.read_text())
    assert st["fingerprint"] == "deck.html:2:bbb" and st["cards"] == 2 and st["date"] == morning.today()
    assert json.loads((home / "published-desk.json").read_text()) == [{"n": 1}, {"n": 2}]


def _topup_prep(home, monkeypatch, new, plan, dropped=()):
    _published(home)
    monkeypatch.setattr(morning, "latest_deck", lambda: {"date": morning.today(), "fingerprint": "deck.html:2:bbb"})
    calls = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    def run(args, **kw):
        calls.append(args)
        (home / "topup.json").write_text(json.dumps({"date": morning.today(), "new": new, "dropped": list(dropped),
                                                     "fingerprint": "deck.html:2:bbb"}))
        (home / "desk-data.json").write_text(json.dumps([{"n": i, "vod": ""} for i in range(1, 118)]))
        (home / "publish-plan.json").write_text(json.dumps(plan))
        return R()
    monkeypatch.setattr(morning.subprocess, "run", run)
    return calls


def test_a_top_up_prep_sends_new_packs_and_the_page_and_removes_nothing(home, monkeypatch, capsys):
    calls = _topup_prep(home, monkeypatch, [116, 117], {"batches": [["img/p1220-16.jpg"]], "remove": []})
    assert morning.cmd_prep() == 0
    out = capsys.readouterr().out
    assert calls[0][-2:] == ["--topup", "07:48"]
    assert "TOP-UP OK" in out and "2 new card(s) since 07:48" in out and "remove =" not in out
    assert '"as":"img/p1220-16.jpg"' in out and '"as":"index.html"' in out
    st = morning.load_status()
    assert st["state"] == "ready" and st["topup"] and st["new"] == [116, 117]


def test_a_top_up_with_nothing_new_publishes_nothing_and_is_not_retried(home, monkeypatch, capsys):
    _topup_prep(home, monkeypatch, [], {"batches": [], "remove": []})
    assert morning.cmd_prep() == 0
    assert "NOTHING NEW" in capsys.readouterr().out
    morning.cmd_wait()                       # a prep that went to the background says the same
    assert "NOTHING NEW" in capsys.readouterr().out
    assert "deck.html:2:bbb" in json.loads(morning.PUBLISHED.read_text())["seen"]
    assert morning.cmd_stamp() == 1          # nothing was prepared, so nothing to stamp
    morning.cmd_check()
    assert "ALREADY PUBLISHED TODAY" in capsys.readouterr().out


def test_after_a_top_up_the_name_check_lists_only_the_new_cards(home, capsys):
    rows = [{"n": 1, "speaker": "a", "text": "Terka said", "notes": ["'Terka' is not in roster.json"]},
            {"n": 116, "speaker": "b", "text": "Kron said", "notes": ["'Kron' is not in roster.json"]}]
    (home / "desk-data.json").write_text(json.dumps(rows))
    morning.save_status(state="ready", topup=True, new=[116])
    morning.cmd_candidates()
    out = capsys.readouterr().out
    assert "#116" in out and "#1 " not in out


def test_top_up_output_passes_the_unattended_guard():
    import importlib.util
    guard_path = Path.home() / ".claude" / "hooks" / "unattended_guard.py"
    if not guard_path.exists():
        pytest.skip("guard hook not installed on this machine")
    spec = importlib.util.spec_from_file_location("guard", guard_path)
    guard = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(guard)
    for call in morning.publish_calls(morning.publish_steps({"batches": [["img/p1220-16.jpg", "img/p1220-17.jpg"]],
                                                             "remove": []})):
        assert not call["remove"]
        assert guard.claude_artifacts_ok("mcp__claude-artifacts__publish_files",
                                         {"slug": morning.SLUG, "base_version": "v1", "files": call["files"]})


def test_a_top_up_that_only_takes_a_card_not_in_english_off_still_publishes_the_page(home, monkeypatch, capsys):
    _topup_prep(home, monkeypatch, [], {"batches": [], "remove": []}, dropped=[115])
    assert morning.cmd_prep() == 0
    out = capsys.readouterr().out
    assert "TOP-UP OK" in out and "1 card(s) not in English come off the page" in out
    assert '"as":"index.html"' in out and "NOTHING NEW" not in out


# ---------------------------------------------------------------- the cloud desk adopts the page

def fake_adopt(monkeypatch, tmp_path, line=None, hang=False, boom=None, rc=0):
    """Stands in for `board/cloud_desk.py adopt --if-seeded`, started in its own session."""
    monkeypatch.setenv("QUOTE_DESK_ADOPT", "1")
    monkeypatch.setattr(morning, "ADOPT_LOG", tmp_path / "logs" / "quote-desk-adopt.log")
    calls = []

    class Child:
        def __init__(self, args, **kw):
            if boom:
                raise boom
            calls.append((args, kw))
            self.returncode = rc
            if line is not None:
                kw["stdout"].write(line + "\n")
                kw["stdout"].flush()

        def wait(self, timeout=None):
            if hang:
                raise morning.subprocess.TimeoutExpired("adopt", timeout)
            return self.returncode

    monkeypatch.setattr(morning.subprocess, "Popen", Child)
    return calls


ADOPTED = json.dumps({"mode": "adopt", "result": "adopted", "build_id": "20261222-071503", "cards": 251,
                      "sent": {"sent": 0, "copied": 37}})


def test_stamp_hands_the_page_to_the_cloud_desk_in_one_more_line(home, monkeypatch, tmp_path, capsys):
    calls = fake_adopt(monkeypatch, tmp_path, line=ADOPTED)
    morning.save_status(state="ready")
    assert morning.cmd_stamp() == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2 and lines[0].startswith(f"Stamped {morning.today()} at ")
    assert lines[1] == ("Cloud desk: this page is now the cloud build 20261222-071503 "
                        "(251 cards; 0 photo pack(s) sent, 37 copied in the bucket).")
    args, kw = calls[0]
    assert args[1].endswith("board/cloud_desk.py") and args[2:] == ["adopt", "--if-seeded"]
    assert kw["start_new_session"] and kw["stdin"] == morning.subprocess.DEVNULL
    assert kw["env"]["QUOTE_BOARD_HOME"] == str(home)


@pytest.mark.parametrize("how, says", [
    ({"boom": OSError("no python")}, "Cloud desk: not adopted (OSError: no python)."),
    ({"line": json.dumps({"result": "failed", "error": "RuntimeError: gcloud signed out"}), "rc": 1},
     "Cloud desk: not adopted (failed: RuntimeError: gcloud signed out)."),
    ({"rc": 1}, "Cloud desk: not adopted (failed: adopt exited 1 without a summary"),
    ({"hang": True}, "Cloud desk: still sending this page; it carries on in the background"),
])
def test_stamp_still_succeeds_and_keeps_its_output_when_the_cloud_adopt_fails(home, monkeypatch, tmp_path,
                                                                              capsys, how, says):
    fake_adopt(monkeypatch, tmp_path, **how)
    morning.save_status(state="ready")
    assert morning.cmd_stamp() == 0
    assert morning.published_today() and morning.PUBLISHED.exists()
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2 and lines[0].startswith("Stamped ") and lines[1].startswith(says)


def test_names_hands_the_repaired_page_over_only_after_a_repair(home, monkeypatch, tmp_path, capsys):
    calls = fake_adopt(monkeypatch, tmp_path, line=ADOPTED)
    monkeypatch.setattr(morning, "roster", lambda: {})
    morning.MARKER.write_text(morning.today() + "\n")
    (home / "desk-data.json").write_text("[]")
    said = {"out": "#1: Terka -> Derke x1"}

    class R:
        returncode, stderr = 0, ""

        @property
        def stdout(self):
            return said["out"]

    monkeypatch.setattr(morning.subprocess, "run", lambda args, **kw: R())
    assert morning.cmd_names('[{"n":1,"was":"Terka","now":"Derke","flag":""}]') == 0
    assert len(calls) == 1 and capsys.readouterr().out.strip().splitlines()[-1].startswith("Cloud desk: ")
    said["out"] = ""                                                    # no card text matched
    assert morning.cmd_names('[{"n":1,"was":"Zzz","now":"Derke","flag":""}]') == 0
    assert len(calls) == 1 and "Cloud desk" not in capsys.readouterr().out


def test_only_the_macs_own_desk_adopts_unless_told(home, monkeypatch):
    monkeypatch.delenv("QUOTE_DESK_ADOPT", raising=False)
    assert not morning.adopt_wanted()                                   # a test's board home
    monkeypatch.setattr(morning, "HOME", Path.home() / "quote-board")
    assert morning.adopt_wanted()
    monkeypatch.setenv("QUOTE_DESK_ADOPT", "0")
    assert not morning.adopt_wanted()


# ---------------------------------------------------------- the cloud's kept cards (26 Dec 2026)

def _morning_prep(home, monkeypatch, pull):
    """A morning prep on a fake deck; `pull` answers the cloud_desk.py pull call."""
    calls = []
    latest = {"date": morning.today(), "cards": 7, "built_at": "x", "fingerprint": "deck.html:1:aaa"}
    monkeypatch.setattr(morning, "latest_deck", lambda: latest)

    def run(cmd, **kw):
        calls.append((Path(cmd[1]).name, *cmd[2:]))
        if "pull" in cmd:
            return pull(cmd, kw)
        calls[-1] += (float(kw["env"]["QUOTE_BOARD_REFRESH_DEADLINE"]), kw["timeout"])
        (home / "desk-data.json").write_text("[]")
        (home / "latest.json").write_text(json.dumps(latest))
        (home / "publish-plan.json").write_text(json.dumps({"batches": [], "remove": []}))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(morning.subprocess, "run", run)
    assert morning.cmd_prep() == 0
    return calls


def test_a_morning_prep_fetches_the_clouds_kept_cards_first(home, monkeypatch, capsys):
    monkeypatch.setenv("QUOTE_DESK_ADOPT", "1")
    calls = _morning_prep(home, monkeypatch, lambda cmd, kw: subprocess.CompletedProcess(
        cmd, 0, stdout='{"mode":"pull","result":"pulled","cards":2,"photos":4}\n', stderr=""))
    assert [c[0] for c in calls] == ["cloud_desk.py", "refresh.py"]
    assert "Cloud desk: 2 kept card(s) fetched from the cloud." in capsys.readouterr().out


@pytest.mark.parametrize("pull", [
    lambda cmd, kw: subprocess.CompletedProcess(cmd, 1, stdout='{"result":"failed","error":"no network"}\n', stderr=""),
    lambda cmd, kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Traceback: boom"),
    lambda cmd, kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, kw["timeout"])),
])
def test_a_pull_that_fails_is_said_and_never_stops_the_desk(home, monkeypatch, capsys, pull):
    monkeypatch.setenv("QUOTE_DESK_ADOPT", "1")
    began = time.time()
    calls = _morning_prep(home, monkeypatch, pull)
    assert [c[0] for c in calls] == ["cloud_desk.py", "refresh.py"]
    out = capsys.readouterr().out
    assert "its kept cards were not fetched" in out and "PREP OK" in out
    _, deadline, timeout = calls[1]            # both steps share the one limit, under the Bash tool's ceiling
    assert deadline <= began + morning.REFRESH_LIMIT + 5 and timeout <= morning.REFRESH_LIMIT


def test_only_the_macs_own_desk_pulls(home, monkeypatch, capsys):
    monkeypatch.delenv("QUOTE_DESK_ADOPT", raising=False)
    calls = _morning_prep(home, monkeypatch, None)
    assert [c[0] for c in calls] == ["refresh.py"]
