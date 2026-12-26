"""board/cloud_desk.py: the Quote Desk built in the cloud (Cloud Run job quote-desk-build, 21 Dec 2026)."""
import base64
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
import sys
import threading
import types
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("cloud_desk", Path(__file__).with_name("cloud_desk.py"))
cloud = importlib.util.module_from_spec(spec)
sys.modules["cloud_desk"] = cloud   # dataclasses look their module up by name
spec.loader.exec_module(cloud)

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 21, 7, 15, 3, tzinfo=UTC)
STATE, OUT = "desk/state-test/", "desk/test/"


class FakeStore:
    """An in-memory bucket with GCS's generation preconditions, recording every write in order."""

    def __init__(self, clock):
        self.clock = clock
        self.objs: dict[str, tuple[bytes, int, dt.datetime]] = {}
        self.gen = 0
        self.log: list[tuple[str, str]] = []
        self.mutex = threading.Lock()

    def _put(self, name, data, how):
        self.gen += 1
        self.objs[name] = (bytes(data), self.gen, self.clock())
        self.log.append((how, name))
        return self.gen

    def put(self, name, data):       # test setup, not logged
        self.gen += 1
        self.objs[name] = (data if isinstance(data, bytes) else data.encode(), self.gen, self.clock())

    def json(self, name):
        return json.loads(self.objs[name][0])

    def list(self, prefix):
        with self.mutex:
            return [cloud.Obj(n, len(d), base64.b64encode(hashlib.md5(d).digest()).decode(), c, g)
                    for n, (d, g, c) in sorted(self.objs.items()) if n.startswith(prefix)]

    def stat(self, name):
        hits = [o for o in self.list(name) if o.name == name]
        return hits[0] if hits else None

    def read(self, name):
        return self.objs[name][0] if name in self.objs else None

    def download(self, name, path):
        path.write_bytes(self.objs[name][0])

    def upload(self, name, *, path=None, data=None):
        with self.mutex:
            self._put(name, path.read_bytes() if path is not None else data, "put")

    def copy(self, src, dst):
        with self.mutex:
            self._put(dst, self.objs[src][0], "copy")

    def delete(self, name, generation=None):
        with self.mutex:
            if name in self.objs and (generation is None or self.objs[name][1] == generation):
                del self.objs[name]
                self.log.append(("delete", name))

    def create(self, name, data, generation=0):
        with self.mutex:
            cur = self.objs.get(name)
            if (cur is None and generation == 0) or (cur is not None and cur[1] == generation):
                return self._put(name, data, "create")
            return None


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(clock):
    return FakeStore(clock)


@pytest.fixture
def home(tmp_path, monkeypatch):
    qb = tmp_path / "qb"
    monkeypatch.setenv("QUOTE_BOARD_HOME", str(qb))
    return qb


def env_for(home):
    return {"QUOTE_BOARD_HOME": str(home), "QUOTE_DESK_STATE_PREFIX": STATE, "QUOTE_DESK_OUT_PREFIX": OUT}


def deck(m, fp="dec21.html:1:aaa", cards=3, date=None):
    return {"date": date or m.today(), "url": "https://example.invalid/deck.html", "cards": cards,
            "built_at": "2026-12-21T05:30:20+00:00", "fingerprint": fp}


def card(n, pack, offset=0, size=10, vod="https://www.twitch.tv/videos/9"):
    return {"n": n, "id": f"id{n}", "key": f"k{n}", "text": f'"quote {n}"', "vod": vod,
            "thumbs": ["data:image/jpeg;base64," + "A" * 200],
            "images": [{"path": f"img/{pack}", "offset": offset, "bytes": size, "pack": 40}]}


def seed(store, m, *, published=None, fp="dec21.html:1:aaa", rows=None, manifest=None, cloud_build=None,
         carry=True):
    """A state as the coordinator seeds it from the Mac (or as an earlier cloud run left it)."""
    store.put(STATE + "latest.json", json.dumps(deck(m, fp)))
    store.put(STATE + "deck_date.txt", "Monday 21 December 2026")
    if published:
        store.put(STATE + "published-date.txt", published + "\n")
        store.put(STATE + "published-state.json", json.dumps(
            {"date": published, "at": "13:16", "fingerprint": fp, "cards": len(rows or []), "seen": []}))
    store.put(STATE + "published-desk.json", json.dumps(rows or []))
    store.put(STATE + "desk-data.json", json.dumps(rows or []))
    store.put(STATE + "published-manifest.json", json.dumps(manifest or []))
    store.put(STATE + "manifest.json", json.dumps(manifest or []))
    if carry:
        store.put(STATE + "carry/abc.json", "{}")
        store.put(STATE + "carry/img/abc-0.jpg", b"jpg")
    if cloud_build:
        store.put(STATE + "cloud-build.json", json.dumps(cloud_build))


def fake_refresh(m, latest, rows, packs, new=()):
    """Stands in for refresh.py: writes what it writes into the board home."""
    calls = []

    def runner(cmd, **kw):
        calls.append(list(map(str, cmd)))
        home = m.HOME
        if (home / "build.json").exists():
            runner.page_builds.append(json.loads((home / "build.json").read_text()))
        if str(cmd[-1]).endswith("build_desk.py"):
            calls[-1].append(json.loads((home / "build.json").read_text())["fingerprint"])
            return types.SimpleNamespace(returncode=0, stdout="page rebuilt\n", stderr="")
        img = home / "pub" / "img"
        img.mkdir(parents=True, exist_ok=True)
        for name, data in packs.items():
            (img / name).write_bytes(data)
        (home / "latest.json").write_text(json.dumps(latest))
        (home / "desk-data.json").write_text(json.dumps(rows))
        (home / "pub" / "quote-desk.html").write_text("<!doctype html><title>Quote Desk</title>")
        names = sorted("img/" + p.name for p in img.iterdir() if p.suffix == ".jpg")
        (home / "manifest.json").write_text(json.dumps(names))
        (home / "publish-plan.json").write_text(json.dumps({"batches": [names], "remove": []}))
        if "--topup" in cmd:
            (home / "topup.json").write_text(json.dumps({"date": latest["date"], "new": list(new), "dropped": [],
                                                         "fingerprint": latest["fingerprint"]}))
        else:
            (home / "deck_date.txt").write_text("Monday 21 December 2026")
        return types.SimpleNamespace(returncode=0, stdout="fake refresh: %d cards\n" % len(rows), stderr="")

    runner.calls, runner.page_builds = calls, []
    return runner


def morning(home):
    m = cloud.load_morning(home)
    m.now = lambda: "07:15"
    return m


def go(store, home, m, runner=None, clock=None):
    return cloud.main(store=store, env=env_for(home), m=m, runner=runner, now=clock or (lambda: T0))


def summary(capsys):
    lines = [x for x in capsys.readouterr().out.splitlines() if x.strip()]
    assert len(lines) == 1, lines
    return json.loads(lines[0])


# ---------------------------------------------------------------- the lock

def test_the_lock_keeps_a_second_run_out_until_the_first_releases_it(store, clock):
    a, b = cloud.Lock(store, STATE + ".lock", now=clock), cloud.Lock(store, STATE + ".lock", now=clock)
    assert a.take()
    assert not b.take()
    a.release()
    assert STATE + ".lock" not in store.objs
    assert b.take()


def test_a_lock_older_than_thirty_minutes_is_taken_over_and_its_owner_cannot_free_the_new_one(store, clock):
    dead = cloud.Lock(store, STATE + ".lock", now=clock)
    assert dead.take()
    clock.t = T0 + dt.timedelta(minutes=29)
    assert not cloud.Lock(store, STATE + ".lock", now=clock).take()
    clock.t = T0 + dt.timedelta(minutes=31)
    fresh = cloud.Lock(store, STATE + ".lock", now=clock)
    assert fresh.take() and fresh.took_over
    dead.release()                                   # the old generation: deletes nothing
    assert STATE + ".lock" in store.objs
    fresh.release()
    assert STATE + ".lock" not in store.objs


def test_a_busy_run_exits_cleanly_and_touches_nothing(store, home, capsys):
    m = morning(home)
    seed(store, m, published="2026-12-20")
    cloud.Lock(store, STATE + ".lock").take()
    before = dict(store.objs)
    assert go(store, home, m) == 0
    assert summary(capsys)["result"] == "busy"
    assert store.objs == before


# ---------------------------------------------------------------- the check

@pytest.fixture
def m(home):
    home.mkdir(parents=True)
    return morning(home)


def test_the_check_decides_as_morning_check_does(m):
    today = m.today()
    assert cloud.decide(m, deck(m, date="2000-01-01"))[0] is None              # not out yet
    assert cloud.decide(m, deck(m))[0] == "morning"                            # a new day's deck
    (m.HOME / "published-date.txt").write_text(today + "\n")
    m.save_published({"date": today, "at": "07:15", "fingerprint": "dec21.html:1:aaa", "cards": 3, "seen": []})
    assert cloud.decide(m, deck(m))[0] is None                                 # the deck already built
    assert cloud.decide(m, deck(m, fp="dec21.html:2:bbb"))[0] == "topup"      # rebuilt since
    m.save_published({"date": today, "at": "07:15", "fingerprint": "dec21.html:1:aaa", "cards": 3,
                      "seen": ["dec21.html:2:bbb"]})
    assert cloud.decide(m, deck(m, fp="dec21.html:2:bbb"))[0] is None          # rebuilt, nothing new: once


def test_nothing_new_exits_fast_without_building_or_saving(store, home, capsys):
    m = morning(home)
    seed(store, m, published=m.today())
    m.latest_deck = lambda: deck(m)
    runner = fake_refresh(m, deck(m), [], {})
    assert go(store, home, m, runner) == 0
    out = summary(capsys)
    assert out["result"] == "nothing new"
    assert runner.calls == []
    assert [how for how, _ in store.log] == ["create", "delete"]               # the lock, and nothing else
    assert not (home / "desk-data.json").exists()                              # only the check's files came down


def test_a_deck_not_out_yet_is_not_ready(store, home, capsys):
    m = morning(home)
    seed(store, m, published="2026-12-20")
    m.latest_deck = lambda: deck(m, date="2026-12-20")
    assert go(store, home, m, fake_refresh(m, deck(m), [], {})) == 0
    assert summary(capsys)["result"] == "not ready"


def test_an_unseeded_state_builds_nothing_and_writes_nothing(store, home, capsys):
    m = morning(home)
    assert go(store, home, m) == 2
    assert summary(capsys)["result"] == "not seeded"
    assert store.objs == {} and store.log == []


# ---------------------------------------------------------------- parts

@pytest.mark.parametrize("limit", [cloud.PART_BYTES, 3_000_000, 400_000])
def test_parts_keep_the_rows_in_order_and_none_is_over_the_limit(limit):
    rows = [{"n": i, "text": "x" * (50_000 + 7919 * i % 90_000), "thumbs": ["🎙️ é"]} for i in range(120)]
    parts = cloud.slice_parts(rows, limit)
    assert len(parts) > 1
    assert all(len(p) <= limit for p in parts)
    assert [r for p in parts for r in json.loads(p)] == rows
    # A part is cut only when the next row would not fit.
    for p, nxt in zip(parts, parts[1:]):
        first = json.dumps(json.loads(nxt)[0], separators=(",", ":")).encode()
        assert len(p) + 1 + len(first) > limit


def test_parts_are_cut_at_1_5mb_unless_the_job_says_lower(tmp_path):
    assert cloud.PART_BYTES == 1_500_000 and cloud.slice_parts.__defaults__ == (1_500_000,)
    base = {"QUOTE_BOARD_HOME": str(tmp_path / "qb")}
    assert cloud.Config.from_env(base).part_bytes == 1_500_000
    assert cloud.Config.from_env({**base, "QUOTE_DESK_PART_BYTES": "750000"}).part_bytes == 750_000
    for bad in ("3000001", "99999", "lots"):
        with pytest.raises(cloud.Refused):
            cloud.Config.from_env({**base, "QUOTE_DESK_PART_BYTES": bad})


def test_a_part_exactly_at_the_limit_is_kept_whole():
    row = {"n": 1, "text": ""}
    base = len(json.dumps(row, separators=(",", ":")))
    row["text"] = "y" * (cloud.PART_BYTES - 2 - base)
    parts = cloud.slice_parts([row])
    assert len(parts) == 1 and len(parts[0]) == cloud.PART_BYTES
    row["text"] += "y"
    with pytest.raises(cloud.BuildFailed):
        cloud.slice_parts([row])


def test_an_empty_desk_is_one_empty_part():
    assert cloud.slice_parts([]) == [b"[]"]


# ---------------------------------------------------------------- a morning build

def test_a_new_days_deck_is_built_published_with_live_json_last_and_stamped(store, home, capsys):
    m = morning(home)
    seed(store, m, published="2026-12-20", manifest=["img/p1220-00.jpg"])
    latest = deck(m, cards=3)
    m.latest_deck = lambda: latest
    rows = [card(1, "p1221-00.jpg"), card(2, "p1221-00.jpg", 10), card(3, "p1221-01.jpg",
                                                                         vod="https://www.youtube.com/watch?v=abcdefghijk")]
    runner = fake_refresh(m, latest, rows, {"p1221-00.jpg": b"0" * 20, "p1221-01.jpg": b"1" * 10})
    assert go(store, home, m, runner) == 0
    out = summary(capsys)
    bid = f"{m.today().replace('-', '')}-071503"
    assert out["result"] == "built" and out["kind"] == "morning" and out["build_id"] == bid
    root = f"{OUT}builds/{bid}/"
    build = store.json(OUT + "live.json")
    assert build == store.json(root + "build.json")
    assert build["build_id"] == bid and cloud.BUILD_ID.match(bid)
    assert build["date"] == m.today() and build["deck_date"] == "Monday 21 December 2026"
    assert build["fingerprint"] == latest["fingerprint"] and build["built_at"] == latest["built_at"]
    assert build["made_at"] == "2026-12-21T07:15:03Z"
    assert (build["kind"], build["since"], build["new"]) == ("morning", None, [])
    assert (build["cards"], build["youtube"], build["parts"]) == (3, 1, 1)
    assert build["packs"] == [{"name": "p1221-00.jpg", "bytes": 20}, {"name": "p1221-01.jpg", "bytes": 10}]
    assert json.loads(store.objs[root + "cards-0.json"][0]) == rows
    assert store.objs[root + "img/p1221-01.jpg"][0] == b"1" * 10
    assert store.objs[root + "quote-desk.html"][0].startswith(b"<!doctype html>")
    # live.json is the last thing written for the build: every file it names is already there.
    writes = [name for how, name in store.log if how in ("put", "copy")]
    live_at = writes.index(OUT + "live.json")
    assert set(writes[:live_at]) >= {root + "build.json", root + "cards-0.json", root + "quote-desk.html",
                                     root + "img/p1221-00.jpg", root + "img/p1221-01.jpg"}
    assert not any(w.startswith(OUT) for w in writes[live_at + 1:])
    # Stamped as `morning stamp` does, and the state is back in GCS.
    assert store.objs[STATE + "published-date.txt"][0].decode().strip() == m.today()
    assert store.json(STATE + "published-manifest.json") == ["img/p1221-00.jpg", "img/p1221-01.jpg"]
    assert store.json(STATE + "published-desk.json") == rows
    pub = store.json(STATE + "published-state.json")
    assert (pub["fingerprint"], pub["cards"], pub["at"]) == (latest["fingerprint"], 3, "07:15")
    assert store.json(STATE + "cloud-build.json")["build_id"] == bid
    assert not any(n.startswith(STATE + p) for n in store.objs for p in ("pub/", "deck.html", "build.json",
                                                                        "transcripts/"))
    assert STATE + "carry/img/abc-0.jpg" in store.objs                         # restored and saved back
    assert STATE + ".lock" not in store.objs
    assert runner.calls[0][1].endswith("refresh.py") and len(runner.calls) == 1
    # The page refresh.py builds embeds this build (build_desk.build_info reads HOME/build.json).
    bd_spec = importlib.util.spec_from_file_location("build_desk_for_test", Path(__file__).with_name("build_desk.py"))
    build_desk = importlib.util.module_from_spec(bd_spec)
    bd_spec.loader.exec_module(build_desk)
    assert runner.page_builds == [{k: build[k] for k in build_desk.BUILD_FIELDS}]
    assert not (home / "build.json").exists()


def test_a_build_names_the_deck_refresh_fetched_when_it_changed_after_the_check(store, home, capsys):
    m = morning(home)
    seed(store, m, published="2026-12-20")
    m.latest_deck = lambda: deck(m)
    newer = deck(m, fp="dec21.html:9:zzz")
    runner = fake_refresh(m, newer, [card(1, "p1221-00.jpg")], {"p1221-00.jpg": b"0" * 10})
    assert go(store, home, m, runner) == 0
    assert summary(capsys)["result"] == "built"
    assert store.json(OUT + "live.json")["fingerprint"] == newer["fingerprint"]
    assert runner.calls[-1][-2].endswith("build_desk.py") and runner.calls[-1][-1] == newer["fingerprint"]


# ---------------------------------------------------------------- top-ups

def test_a_rebuilt_deck_tops_up_the_cloud_build_and_copies_its_packs(store, home, tmp_path, capsys, clock):
    m = morning(home)
    first = [card(1, "p1221-00.jpg"), card(2, "p1221-00.jpg", 10)]
    seed(store, m, published="2026-12-20")
    m.latest_deck = lambda: deck(m)
    assert go(store, home, m, fake_refresh(m, deck(m), first, {"p1221-00.jpg": b"0" * 20})) == 0
    morning_id = summary(capsys)["build_id"]

    home2 = tmp_path / "qb2"
    m2 = morning(home2)
    later = deck(m2, fp="dec21.html:2:bbb", cards=4)
    m2.latest_deck = lambda: later
    rows = first + [card(3, "p1221-01.jpg")]
    runner = fake_refresh(m2, later, rows, {"p1221-01.jpg": b"1" * 10}, new=[3])
    clock.t = T0 + dt.timedelta(hours=10)
    m2.now = lambda: "17:15"
    assert cloud.main(store=store, env=env_for(home2), m=m2, runner=runner, now=clock) == 0
    out = summary(capsys)
    assert out["result"] == "built" and out["kind"] == "topup"
    assert runner.calls[0][-2:] == ["--topup", "07:15"]
    build = store.json(OUT + "live.json")
    assert (build["kind"], build["since"], build["new"], build["cards"]) == ("topup", "07:15", [3], 3)
    assert [p["name"] for p in build["packs"]] == ["p1221-00.jpg", "p1221-01.jpg"]
    root = f"{OUT}builds/{build['build_id']}/"
    assert ("copy", root + "img/p1221-00.jpg") in store.log                   # copied inside the bucket
    assert ("put", root + "img/p1221-01.jpg") in store.log                    # only the new pack is sent
    assert store.objs[root + "img/p1221-00.jpg"][0] == b"0" * 20
    assert f"{OUT}builds/{morning_id}/build.json" in store.objs                # the morning build stays
    assert store.json(STATE + "published-state.json")["fingerprint"] == later["fingerprint"]


def morning_then(store, home, tmp_path, capsys, first, packs):
    """A morning build that is live, and a second board home ready for the next run."""
    m = morning(home)
    seed(store, m, published="2026-12-20")
    m.latest_deck = lambda: deck(m)
    assert cloud.main(store=store, env=env_for(home), m=m, runner=fake_refresh(m, deck(m), first, packs),
                      now=lambda: T0) == 0
    built = summary(capsys)
    assert built["result"] == "built", built
    m2 = morning(tmp_path / "qb2")
    m2.now = lambda: "17:15"
    return built["build_id"], m2


def test_a_pack_the_cards_point_at_but_this_disk_lacks_is_copied_in_from_the_live_build(store, home, tmp_path,
                                                                                         capsys, clock):
    first = [card(1, "p1221-00.jpg"), card(2, "p1221-05.jpg")]
    morning_id, m2 = morning_then(store, home, tmp_path, capsys, first,
                                  {"p1221-00.jpg": b"0" * 10, "p1221-05.jpg": b"5" * 10})
    store.put(STATE + "published-manifest.json", json.dumps(["img/p1221-00.jpg"]))   # 05 never reaches the disk
    later = deck(m2, fp="dec21.html:2:bbb")
    m2.latest_deck = lambda: later
    clock.t = T0 + dt.timedelta(hours=10)
    runner = fake_refresh(m2, later, first + [card(3, "p1221-06.jpg")], {"p1221-06.jpg": b"6" * 10}, new=[3])
    assert cloud.main(store=store, env=env_for(tmp_path / "qb2"), m=m2, runner=runner, now=clock) == 0
    out = summary(capsys)
    assert out["result"] == "built" and out["sent"]["brought_in"] == ["p1221-05.jpg"]
    build = store.json(OUT + "live.json")
    root = f"{OUT}builds/{build['build_id']}/"
    assert [p["name"] for p in build["packs"]] == ["p1221-00.jpg", "p1221-05.jpg", "p1221-06.jpg"]
    assert ("copy", root + "img/p1221-05.jpg") in store.log and store.objs[root + "img/p1221-05.jpg"][0] == b"5" * 10
    assert ("put", root + "img/p1221-05.jpg") not in store.log                  # never downloaded and sent again
    assert "img/p1221-05.jpg" in store.json(STATE + "published-manifest.json")


def test_a_card_whose_photos_are_nowhere_keeps_the_old_live_json_and_fails(store, home, tmp_path, capsys, clock):
    first = [card(1, "p1221-00.jpg")]
    morning_id, m2 = morning_then(store, home, tmp_path, capsys, first, {"p1221-00.jpg": b"0" * 10})
    live = store.objs[OUT + "live.json"]
    later = deck(m2, fp="dec21.html:2:bbb")
    m2.latest_deck = lambda: later
    clock.t = T0 + dt.timedelta(hours=10)
    runner = fake_refresh(m2, later, first + [card(3, "p1221-09.jpg")], {}, new=[3])   # 09 was never written
    assert cloud.main(store=store, env=env_for(tmp_path / "qb2"), m=m2, runner=runner, now=clock) == 1
    out = summary(capsys)
    assert out["result"] == "failed" and "img/p1221-09.jpg" in out["error"]
    assert store.objs[OUT + "live.json"] == live
    assert store.json(STATE + "published-state.json")["fingerprint"] == deck(m2)["fingerprint"]   # not stamped
    assert STATE + ".lock" not in store.objs


def test_live_json_that_cannot_be_read_names_no_build_and_photo_less_rows_need_no_file(store):
    cfg = types.SimpleNamespace(out=OUT)          # live_build reads only the output prefix
    assert cloud.live_build(store, cfg) is None
    for body in (b"{not json", b"[1, 2]", b'{"build_id": "../x"}', b'{"build_id": 7}'):
        store.put(OUT + "live.json", body)
        assert cloud.live_build(store, cfg) is None
    store.put(OUT + "live.json", json.dumps({"build_id": "20261221-071503"}))
    assert cloud.live_build(store, cfg) == "20261221-071503"
    rows = [{"images": [{"path": "img/a.jpg"}, {"path": ""}, {}, "img/x.jpg"]}, {"images": None}, {}]
    assert cloud.pointed_at(rows) == {"img/a.jpg"}


def test_a_topup_with_nothing_new_is_marked_seen_and_publishes_nothing(store, home, tmp_path, capsys):
    m = morning(home)
    rows = [card(1, "p1221-00.jpg")]
    seed(store, m, published="2026-12-20")
    m.latest_deck = lambda: deck(m)
    assert go(store, home, m, fake_refresh(m, deck(m), rows, {"p1221-00.jpg": b"0" * 10})) == 0
    summary(capsys)
    live = store.objs[OUT + "live.json"]

    m2 = morning(tmp_path / "qb2")
    later = deck(m2, fp="dec21.html:2:bbb")
    m2.latest_deck = lambda: later
    assert cloud.main(store=store, env=env_for(tmp_path / "qb2"), m=m2,
                      runner=fake_refresh(m2, later, rows, {}, new=[]), now=lambda: T0) == 0
    assert summary(capsys)["result"] == "nothing new"
    assert store.objs[OUT + "live.json"] == live
    assert store.json(STATE + "published-state.json")["seen"] == [later["fingerprint"]]


def test_a_topup_on_a_state_from_the_mac_builds_the_whole_deck(store, home, capsys):
    m = morning(home)
    seed(store, m, published=m.today(), rows=[card(1, "p1221-00.jpg")], manifest=["img/p1221-00.jpg"])
    later = deck(m, fp="dec21.html:2:bbb")
    m.latest_deck = lambda: later
    runner = fake_refresh(m, later, [card(1, "p1221-00.jpg"), card(2, "p1221-00.jpg", 10)],
                          {"p1221-00.jpg": b"0" * 20})
    assert go(store, home, m, runner) == 0
    out = summary(capsys)
    assert out["result"] == "built" and out["kind"] == "morning" and "rebuilt" in out
    assert "--topup" not in runner.calls[0]
    assert store.json(OUT + "live.json")["cards"] == 2


def test_a_failed_refresh_publishes_nothing_and_keeps_the_state(store, home, capsys):
    m = morning(home)
    seed(store, m, published="2026-12-20")
    m.latest_deck = lambda: deck(m)
    before = dict(store.objs)

    def broken(cmd, **kw):
        return types.SimpleNamespace(returncode=3, stdout="", stderr="OVER CAP: 600 photo files")

    assert go(store, home, m, broken) == 1
    out = summary(capsys)
    assert out["result"] == "failed" and "OVER CAP" in out["error"]
    assert store.objs == before                                               # lock released, nothing else


# ---------------------------------------------------------------- prune

def test_prune_drops_builds_older_than_three_days_but_never_the_live_one(store, clock):
    cfg = cloud.Config(home=Path("/nonexistent"), state=STATE, out=OUT)
    old, live_old, recent = "20261217-071500", "20261216-071500", "20261220-071500"
    clock.t = T0 - dt.timedelta(days=5)
    for bid in (old, live_old):
        store.put(f"{OUT}builds/{bid}/build.json", "{}")
        store.put(f"{OUT}builds/{bid}/img/p1217-00.jpg", b"x")
    store.put(f"{OUT}builds/notes/readme.txt", "kept: not a build folder")
    clock.t = T0 - dt.timedelta(days=1)
    store.put(f"{OUT}builds/{recent}/build.json", "{}")
    gone = cloud.prune(store, cfg, {live_old}, T0)
    assert gone == [old]
    assert not any(n.startswith(f"{OUT}builds/{old}/") for n in store.objs)
    assert f"{OUT}builds/{live_old}/img/p1217-00.jpg" in store.objs
    assert f"{OUT}builds/{recent}/build.json" in store.objs
    assert f"{OUT}builds/notes/readme.txt" in store.objs


# ---------------------------------------------------------------- state and settings

def test_the_state_leaves_out_what_every_run_rebuilds():
    keep = ["published-date.txt", "carry/abc.json", "carry/img/abc-0.jpg", "morning/status.json", "vodcheck.json"]
    drop = ["deck.html", "pub/quote-desk.html", "pub/img/p1221-00.jpg", "transcripts/n-x-1.json", "build.json",
            ".lock", "morning/prep.lock", "published-state.tmp", "../x", "a//b", ""]
    assert all(cloud.state_name(x) for x in keep)
    assert not any(cloud.state_name(x) for x in drop)


def test_saving_the_state_mirrors_deletions_but_never_touches_the_lock(store, tmp_path):
    store.put(STATE + ".lock", "{}")
    store.put(STATE + "carry/old.json", "{}")
    store.put(STATE + "latest.json", "{}")
    (tmp_path / "carry").mkdir()
    (tmp_path / "latest.json").write_text("{}")
    (tmp_path / "carry" / "new.json").write_text("{}")
    (tmp_path / "deck.html").write_text("big")
    got = cloud.save_state(store, STATE, tmp_path)
    assert got == {"sent": 1, "deleted": 1, "files": 2}
    assert set(store.objs) == {STATE + ".lock", STATE + "latest.json", STATE + "carry/new.json"}


def test_settings_refuse_the_macs_desk_a_used_folder_and_overlapping_prefixes(tmp_path):
    with pytest.raises(cloud.Refused):
        cloud.Config.from_env({})
    with pytest.raises(cloud.Refused):
        cloud.Config.from_env({"QUOTE_BOARD_HOME": str(Path.home() / "quote-board")})
    (tmp_path / "used").mkdir()
    (tmp_path / "used" / "x").write_text("x")
    with pytest.raises(cloud.Refused):
        cloud.Config.from_env({"QUOTE_BOARD_HOME": str(tmp_path / "used")})
    with pytest.raises(cloud.Refused):
        cloud.Config.from_env({"QUOTE_BOARD_HOME": str(tmp_path / "qb"), "QUOTE_DESK_STATE_PREFIX": "desk/",
                               "QUOTE_DESK_OUT_PREFIX": "desk/"})
    with pytest.raises(cloud.Refused):
        cloud.Config.from_env({"QUOTE_BOARD_HOME": str(tmp_path / "qb"), "QUOTE_DESK_STATE_PREFIX": "../x"})
    cfg = cloud.Config.from_env({"QUOTE_BOARD_HOME": str(tmp_path / "qb")})
    assert (cfg.state, cfg.out, cfg.bucket) == ("desk/state/", "desk/", "polymarketval-quote-state")
    cfg = cloud.Config.from_env({"QUOTE_BOARD_HOME": str(tmp_path / "qb"), "QUOTE_DESK_STATE_PREFIX": STATE,
                                 "QUOTE_DESK_OUT_PREFIX": "/desk/test"})
    assert (cfg.state, cfg.out) == (STATE, OUT)


# ---------------------------------------------------------------- adopt: the Mac's page becomes the cloud's build

PACKS = {"p1221-00.jpg": b"0" * 20, "p1221-01.jpg": b"1" * 10}
STATE_SHAPE = ["carry/abc.json", "carry/img/abc-0.jpg", "cloud-build.json", "deck_date.txt", "desk-data.json",
               "latest.json", "manifest.json", "morning/status.json", "politics-data.json", "publish-plan.json",
               "published-date.txt", "published-desk.json", "published-manifest.json", "published-state.json",
               "static-desks.json", "vodcheck.json"]


def repaired_rows():
    rows = [card(1, "p1221-00.jpg"), card(2, "p1221-00.jpg", 10), card(3, "p1221-01.jpg")]
    rows[1]["text"] = '"Karmine Corp are back"'          # `morning names` fixed "carmine c"
    return rows


def mac_home(base, m, rows, packs=PACKS, *, fp="dec21.html:1:aaa", at="07:05", status=None, stamped=True):
    """George's ~/quote-board after `morning stamp` (and `morning names`): what adopt reads."""
    h = base / "mac"
    for d in ("pub/img", "morning", "carry/img", "transcripts"):
        (h / d).mkdir(parents=True, exist_ok=True)
    today = m.today()
    names = sorted("img/" + n for n in packs)
    files = {
        "latest.json": json.dumps(deck(m, fp)), "deck_date.txt": "Monday 21 December 2026",
        "deck.html": "<html>the whole deck</html>", "transcripts/a.json": "{}",
        "pub/quote-desk.html": "<!doctype html><title>The Mac's page</title>", "pub/preview.html": "x",
        "manifest.json": json.dumps(names), "published-manifest.json": json.dumps(names),
        "desk-data.json": json.dumps(rows), "published-desk.json": json.dumps(rows),
        "publish-plan.json": json.dumps({"batches": [names], "remove": []}), "vodcheck.json": "{}",
        "politics-data.json": "[]", "static-desks.json": "[]", "carry/abc.json": "{}",
        "morning/status.json": json.dumps(status or {"date": today, "state": "ready", "cards": len(rows)}),
        f"morning/names-{today}.json": "[]", "morning/prep.lock": "", "published-date.txt.morning-0720": today,
    }
    if stamped:
        files["published-date.txt"] = today + "\n"
        files["published-state.json"] = json.dumps({"date": today, "at": at, "fingerprint": fp,
                                                    "cards": len(rows), "seen": []})
    for rel, text in files.items():
        (h / rel).write_text(text)
    (h / "carry" / "img" / "abc-0.jpg").write_bytes(b"jpg")
    for name, data in packs.items():
        (h / "pub" / "img" / name).write_bytes(data)
    return h


def files_of(home):
    return {p.relative_to(home).as_posix(): (p.stat().st_mtime_ns, hashlib.md5(p.read_bytes()).hexdigest())
            for p in sorted(home.rglob("*")) if p.is_file()}


def adopt(store, mac, m, *, clock=None, args=("adopt",), sleep=None):
    env = {"QUOTE_BOARD_HOME": str(mac), "QUOTE_DESK_STATE_PREFIX": STATE, "QUOTE_DESK_OUT_PREFIX": OUT}
    return cloud.main(list(args), store=store, env=env, now=clock or (lambda: T0), today=m.today,
                      sleep=sleep or (lambda s: None))


def test_adopt_makes_the_macs_stamped_page_the_live_build_and_leaves_the_state_a_stamp_would(store, home,
                                                                                            tmp_path, capsys):
    m = morning(home)
    rows = repaired_rows()
    mac = mac_home(tmp_path, m, rows)
    before = files_of(mac)
    assert adopt(store, mac, m) == 0
    out = summary(capsys)
    bid = f"{m.today().replace('-', '')}-071503"
    assert out["result"] == "adopted" and out["build_id"] == bid and out["mode"] == "adopt"
    root = f"{OUT}builds/{bid}/"
    build = store.json(OUT + "live.json")
    assert build == store.json(root + "build.json")
    latest = deck(m)
    assert (build["date"], build["fingerprint"], build["built_at"]) == (m.today(), latest["fingerprint"],
                                                                         latest["built_at"])
    assert (build["kind"], build["since"], build["new"], build["cards"], build["parts"]) == ("morning", None, [], 3, 1)
    assert build["deck_date"] == "Monday 21 December 2026" and build["made_at"] == "2026-12-21T07:15:03Z"
    assert build["packs"] == [{"name": "p1221-00.jpg", "bytes": 20}, {"name": "p1221-01.jpg", "bytes": 10}]
    assert json.loads(store.objs[root + "cards-0.json"][0]) == rows                 # the repaired rows
    assert store.objs[root + "quote-desk.html"][0] == (mac / "pub" / "quote-desk.html").read_bytes()
    assert store.objs[root + "img/p1221-01.jpg"][0] == b"1" * 10
    # <state> is what this job's build and stamp leave, made from the stamped page.
    assert sorted(n[len(STATE):] for n in store.objs if n.startswith(STATE)) == STATE_SHAPE
    assert store.json(STATE + "published-desk.json") == rows == store.json(STATE + "desk-data.json")
    assert store.json(STATE + "published-manifest.json") == ["img/p1221-00.jpg", "img/p1221-01.jpg"]
    assert store.json(STATE + "manifest.json") == ["img/p1221-00.jpg", "img/p1221-01.jpg"]
    assert store.json(STATE + "published-state.json")["at"] == "07:05"
    made = store.json(STATE + "cloud-build.json")
    assert (made["build_id"], made["out"], made["kind"], made["adopted"]) == (bid, OUT, "morning", True)
    # The state comes before live.json, cloud-build.json last of it; live.json is the last write.
    writes = [name for how, name in store.log if how in ("put", "copy")]
    assert writes[-2:] == [STATE + "cloud-build.json", OUT + "live.json"]
    assert STATE + ".lock" not in store.objs
    assert files_of(mac) == before                                                   # the Mac's desk is only read


def kept(cid, day, *, topup=True, photos=2, **extra):
    """A kept card as refresh.py's keep_card writes it, with the names of its photo files."""
    row = {"n": 3, "id": cid, "speaker": "tarik", "text": f'"{cid} is overtuned"', "notes": [], "thumbs": [],
           "vod": "https://www.twitch.tv/videos/7", "carriedFrom": day,
           "images": [{"path": f"{cid}-{i}.jpg", "bytes": 5} for i in range(photos)], **extra}
    return {**row, "topupDay": day} if topup else row


def put_kept(store, row, *, without=()):
    store.put(STATE + f"carry/{row['id']}.json", json.dumps(row))
    for im in row["images"]:
        if im["path"] not in without:
            store.put(STATE + "carry/img/" + im["path"], b"photo")


def carried_in(store):
    return sorted(n[len(STATE):] for n in store.objs if n.startswith(STATE + "carry/"))


def days_before(m, days):
    return (dt.date.fromisoformat(m.today()) - dt.timedelta(days=days)).isoformat()


def test_adopt_keeps_the_evening_cards_the_mac_never_saw_and_clears_the_old_ones(store, home, tmp_path, capsys):
    """25 Dec 2026, 23:20: the cloud added two of tarik's cards. The Mac slept, built its page the next day
    without them, and adopt deleted them from the state, so they never came back."""
    m = morning(home)
    put_kept(store, kept("late", days_before(m, 1)))
    put_kept(store, kept("ancient", days_before(m, 30)))
    put_kept(store, kept("half", days_before(m, 1)), without=("half-1.jpg",))
    store.put(STATE + "carry/broken.json", "{")
    assert adopt(store, mac_home(tmp_path, m, repaired_rows()), m) == 0
    out = summary(capsys)
    assert out["result"] == "adopted" and out["state"]["kept"] == 1
    assert carried_in(store) == ["carry/abc.json", "carry/img/abc-0.jpg", "carry/img/late-0.jpg",
                                 "carry/img/late-1.jpg", "carry/late.json"]


def pull(store, mac, m):
    env = {"QUOTE_BOARD_HOME": str(mac), "QUOTE_DESK_STATE_PREFIX": STATE, "QUOTE_DESK_OUT_PREFIX": OUT}
    return cloud.main(["pull"], store=store, env=env, today=m.today)


def test_pull_fetches_the_cards_the_cloud_kept_and_never_touches_the_macs_own(store, home, tmp_path, capsys):
    m = morning(home)
    mac = mac_home(tmp_path, m, repaired_rows())
    mine = kept("mine", days_before(m, 1), text='"Karmine Corp are back"')      # the Mac repaired its name
    (mac / "carry" / "mine.json").write_text(json.dumps(mine))
    put_kept(store, {**mine, "text": '"carmine c are back"'})
    put_kept(store, kept("late", days_before(m, 1)))
    put_kept(store, kept("saving", days_before(m, 1)), without=("saving-0.jpg",))   # the cloud is mid-save
    put_kept(store, kept("ancient", days_before(m, 30)))
    put_kept(store, kept("sneaky", days_before(m, 1), images=[{"path": "../../pub/quote-desk.html"}]))
    before = files_of(mac)
    wrote = list(store.log)
    assert pull(store, mac, m) == 0
    out = summary(capsys)
    assert (out["mode"], out["result"], out["cards"], out["photos"]) == ("pull", "pulled", 1, 2)
    after = files_of(mac)
    assert set(after) - set(before) == {"carry/late.json", "carry/img/late-0.jpg", "carry/img/late-1.jpg"}
    assert all(after[k] == v for k, v in before.items())
    assert store.log == wrote                                                    # the cloud is only read


def test_a_failed_pull_says_so_and_leaves_no_half_card(store, home, tmp_path, capsys):
    m = morning(home)
    mac = mac_home(tmp_path, m, repaired_rows())
    put_kept(store, kept("late", days_before(m, 1)))

    def gone(name, path):
        raise OSError("connection reset")

    store.download = gone
    assert pull(store, mac, m) == 1
    assert summary(capsys)["result"] == "failed"
    assert not (mac / "carry" / "late.json").exists()


def test_after_adopt_the_cloud_finds_nothing_new_and_tops_up_the_repaired_rows(store, home, tmp_path, capsys,
                                                                                clock):
    m = morning(home)
    rows = repaired_rows()
    assert adopt(store, mac_home(tmp_path, m, rows), m) == 0
    adopted = summary(capsys)["build_id"]
    # The same deck: the next cloud run stops at the check.
    m.latest_deck = lambda: deck(m)
    runner = fake_refresh(m, deck(m), [], {})
    assert go(store, home, m, runner) == 0
    assert summary(capsys)["result"] == "nothing new" and runner.calls == []
    # A rebuilt deck: a top-up of the Mac's repaired rows, on the adopted build's packs.
    home2 = tmp_path / "qb2"
    m2 = morning(home2)
    m2.now = lambda: "17:20"
    later = deck(m2, fp="dec21.html:2:bbb", cards=4)
    m2.latest_deck = lambda: later
    inner = fake_refresh(m2, later, rows + [card(4, "p1221-02.jpg")], {"p1221-02.jpg": b"2" * 10}, new=[4])
    seen = {}

    def runner2(cmd, **kw):
        if "--topup" in cmd:
            seen["rows"] = json.loads((home2 / "published-desk.json").read_text())
            seen["packs"] = sorted(p.name for p in (home2 / "pub" / "img").iterdir())
            seen["since"] = cmd[-1]
        return inner(cmd, **kw)

    clock.t = T0 + dt.timedelta(hours=10)
    assert cloud.main(store=store, env=env_for(home2), m=m2, runner=runner2, now=clock) == 0
    out = summary(capsys)
    assert out["result"] == "built" and out["kind"] == "topup"
    assert seen == {"rows": rows, "packs": ["p1221-00.jpg", "p1221-01.jpg"], "since": "07:05"}
    build = store.json(OUT + "live.json")
    root = f"{OUT}builds/{build['build_id']}/"
    assert (build["since"], build["new"]) == ("07:05", [4])
    assert ("copy", root + "img/p1221-00.jpg") in store.log and ("copy", root + "img/p1221-01.jpg") in store.log
    assert ("put", root + "img/p1221-02.jpg") in store.log                          # only the new pack is sent
    assert store.objs[root + "img/p1221-01.jpg"][0] == store.objs[f"{OUT}builds/{adopted}/img/p1221-01.jpg"][0]
    assert "adopted" not in store.json(STATE + "cloud-build.json")                  # the cloud's own now


def test_adopt_waits_for_a_cloud_runs_lock_and_gives_up_after_ten_minutes(store, home, tmp_path, capsys, clock):
    m = morning(home)
    mac = mac_home(tmp_path, m, repaired_rows())
    job = cloud.Lock(store, STATE + ".lock", now=clock)
    assert job.take()
    naps = []

    def sleep(s):
        naps.append(s)
        clock.t += dt.timedelta(seconds=s)
        if len(naps) == 3:
            job.release()

    assert adopt(store, mac, m, clock=clock, sleep=sleep) == 0
    out = summary(capsys)
    assert out["result"] == "adopted" and naps == [15, 15, 15] and out["lock"] == "taken after 45s"
    other = FakeStore(clock)
    assert cloud.Lock(other, STATE + ".lock", now=clock).take()
    held, naps = dict(other.objs), []
    assert adopt(other, mac, m, clock=clock, sleep=naps.append) == 1
    out = summary(capsys)
    assert out["result"] == "busy" and sum(naps) == 600 and out["held_by"]["who"] == "job"
    assert other.objs == held                                                        # nothing written


class LosingStore(FakeStore):
    """Loses one photo pack on its way up without an error, as a fault might."""

    def upload(self, name, *, path=None, data=None):
        if not name.endswith("img/p1221-01.jpg"):
            super().upload(name, path=path, data=data)


class SlowLine(FakeStore):
    """A home uplink: the first `cuts` tries of one pack time out."""

    def __init__(self, clock, cuts):
        super().__init__(clock)
        self.cuts = cuts

    def upload(self, name, *, path=None, data=None):
        if name.endswith("img/p1221-01.jpg") and self.cuts:
            self.cuts -= 1
            raise TimeoutError("read timed out")
        super().upload(name, path=path, data=data)


def test_a_photo_pack_that_times_out_is_sent_again_and_the_rest_are_not(home, tmp_path, capsys, clock):
    """26 Dec 2026: one of twelve packs timed out, and the whole hand-over was dropped."""
    m = morning(home)
    store = SlowLine(clock, cuts=1)
    seed(store, m, published=m.today())
    assert adopt(store, mac_home(tmp_path, m, repaired_rows()), m) == 0
    out = summary(capsys)
    assert out["result"] == "adopted" and out["sent"]["sent"] == out["packs"]
    puts = [n for how, n in store.log if how == "put" and "/img/p1221-" in n and "/builds/" in n]
    assert len(puts) == len(set(puts)) == out["packs"]


def test_an_adopt_that_was_cut_short_leaves_its_packs_for_the_next(home, tmp_path, capsys, clock):
    m = morning(home)
    store = SlowLine(clock, cuts=cloud.PACK_TRIES)
    seed(store, m, published=m.today())
    mac = mac_home(tmp_path, m, repaired_rows())
    assert adopt(store, mac, m) == 1
    assert summary(capsys)["result"] == "failed"
    clock.t += dt.timedelta(minutes=1)
    assert adopt(store, mac, m) == 0
    out = summary(capsys)
    assert out["result"] == "adopted" and out["sent"]["sent"] == 1          # only the one that never got there
    assert out["sent"]["copied"] + out["sent"]["kept"] == out["packs"] - 1


def test_adopt_checks_every_photo_path_and_keeps_the_old_live_json_and_state(home, tmp_path, capsys, clock):
    m = morning(home)
    store = LosingStore(clock)
    store.put(OUT + "live.json", json.dumps({"build_id": "20261221-060000", "date": m.today()}))
    seed(store, m, published=m.today())
    kept = {n: d for n, (d, _, _) in store.objs.items()}
    assert adopt(store, mac_home(tmp_path, m, repaired_rows()), m) == 1
    out = summary(capsys)
    assert out["result"] == "failed" and "img/p1221-01.jpg" in out["error"]
    assert {n: d for n, (d, _, _) in store.objs.items() if not n.startswith(OUT + "builds/")} == kept
    assert STATE + ".lock" not in store.objs


def test_adopt_refuses_a_page_whose_photo_pack_is_not_on_the_mac_and_writes_nothing(store, home, tmp_path, capsys):
    m = morning(home)
    mac = mac_home(tmp_path, m, repaired_rows())
    (mac / "pub" / "img" / "p1221-01.jpg").unlink()
    assert adopt(store, mac, m) == 1
    out = summary(capsys)
    assert out["result"] == "failed" and "p1221-01.jpg" in out["error"]
    assert store.objs == {} and store.log == []


def test_adopt_skips_what_is_not_todays_stamped_page_and_a_page_already_live(store, home, tmp_path, capsys, clock):
    m = morning(home)
    rows = repaired_rows()
    assert adopt(store, mac_home(tmp_path / "a", m, rows, stamped=False), m) == 0
    assert summary(capsys)["result"] == "skipped" and store.objs == {}
    moved = mac_home(tmp_path / "b", m, rows)
    (moved / "latest.json").write_text(json.dumps(deck(m, fp="dec21.html:3:ccc")))   # fetched, not published
    assert adopt(store, moved, m) == 0
    out = summary(capsys)
    assert out["result"] == "skipped" and "does not show" in out["why"] and store.objs == {}

    mac = mac_home(tmp_path / "c", m, rows)
    assert adopt(store, mac, m) == 0 and summary(capsys)["result"] == "adopted"
    live = store.objs[OUT + "live.json"]
    clock.t = T0 + dt.timedelta(minutes=5)
    assert adopt(store, mac, m, clock=clock) == 0
    out = summary(capsys)
    assert out["result"] == "skipped" and "already" in out["why"] and store.objs[OUT + "live.json"] == live
    # `morning names` rewrote published-desk.json: that page goes live, its packs copied in the bucket.
    repaired = [dict(r) for r in rows]
    repaired[0]["text"] = '"Derke on Neon"'
    path = mac / "published-desk.json"
    path.write_text(json.dumps(repaired))
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    clock.t = T0 + dt.timedelta(minutes=10)
    assert adopt(store, mac, m, clock=clock) == 0
    out = summary(capsys)
    assert out["result"] == "adopted" and (out["sent"]["sent"], out["sent"]["copied"]) == (0, 2)
    assert store.json(STATE + "published-desk.json") == repaired == json.loads(
        store.objs[f"{OUT}builds/{out['build_id']}/cards-0.json"][0])


def test_adopt_waits_while_a_prep_runs_and_the_hooks_adopt_waits_for_the_first_by_hand(store, home, tmp_path,
                                                                                         capsys):
    m = morning(home)
    mac = mac_home(tmp_path, m, repaired_rows())
    with open(mac / "morning" / "prep.lock", "a") as running:
        fcntl.flock(running, fcntl.LOCK_EX)
        assert adopt(store, mac, m) == 0
    out = summary(capsys)
    assert out["result"] == "skipped" and "prep is running" in out["why"]
    assert adopt(store, mac, m, args=("adopt", "--if-seeded")) == 0                 # desk/state/ not seeded yet
    out = summary(capsys)
    assert out["result"] == "skipped" and "first adopt is run by hand" in out["why"]
    assert store.objs == {} and store.log == []


def test_adopt_settings_and_the_clouds_own_stamp_never_adopts(store, home, tmp_path, capsys, monkeypatch):
    assert cloud.main(["adopt"], store=store, env={"QUOTE_BOARD_HOME": str(tmp_path / "nothing")}) == 2
    assert summary(capsys)["result"] == "refused"
    assert cloud.main(["adopt", "--now"], store=store, env={}) == 2
    assert summary(capsys)["result"] == "refused"
    assert cloud.main(["publish"], store=store, env={}) == 2
    assert summary(capsys)["result"] == "refused"
    m = morning(home)
    monkeypatch.setenv("QUOTE_DESK_ADOPT", "1")
    monkeypatch.setattr(cloud.subprocess, "Popen", lambda *a, **k: pytest.fail("the cloud adopted"))
    home.mkdir(parents=True)
    m.save_status(state="ready")
    assert m.cmd_stamp() == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith("Stamped ")                     # no "Cloud desk:" line
