"""Liquipedia photos for speakers Riot's Flickr cannot cover, and only from the person's own page.

Subroza retired before Riot's Flickr accounts existed, and every card of his was dropped for want of a photo.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hermes_images import liquipedia as lp  # noqa: E402

MA, CA, FR = lp.flag_of("Morocco"), lp.flag_of("Canada"), lp.flag_of("France")
SUBROZA = {"handle": "Subroza", "flag": MA, "aliases": ["subroza"]}


def page(title, infobox="player", **fields):
    body = "\n".join(f"|{k}={v}" for k, v in fields.items())
    text = "{{Infobox " + infobox + "\n" + body + "\n}}" if infobox else "Some article"
    return {"query": {"pages": {"1": {"title": title, "revisions": [{"slots": {"main": {"*": text}}}]}}}}


def fake_liquipedia(pages, files):
    calls = []

    def fetch(url):
        calls.append(url)
        if "prop=imageinfo" in url:
            return json.dumps({"query": {"pages": {str(i): {"title": "File:" + f, "imageinfo": [{"url": "https://liquipedia.net/commons/images/" + f}]}
                                                   for i, f in enumerate(files)}}}).encode()
        wiki = url.split("liquipedia.net/")[1].split("/")[0]
        return json.dumps(pages.get(wiki, {"query": {"pages": {"-1": {"title": "x", "missing": ""}}}})).encode()
    return fetch, calls


def test_only_his_valorant_page_is_used(tmp_path):
    """The Counter-Strike page is the same man and still the wrong photo.

    This test used to assert the opposite. Its second photo — "Subroza at
    BLAST 2019", a CS:GO event — is exactly what shipped on his cards in the
    20 September deck, which is how the rule was found.
    """
    fetch, calls = fake_liquipedia({
        "valorant": page("Subroza", id="Subroza", name="Yassine Taoufik", country="Canada", country2="Morocco", image="TSM_Subroza.jpg"),
        "counterstrike": page("Subroza", id="Subroza", name="Yassine Taoufik", country="Canada", country2="Morocco", image="Subroza at BLAST 2019.jpg"),
    }, ["TSM_Subroza.jpg", "Subroza at BLAST 2019.jpg"])
    got = lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None).photos(SUBROZA, 2)
    assert [(g["wiki"], g["file"]) for g in got] == [("valorant", "TSM_Subroza.jpg")]
    assert all(g["url"].startswith("https://liquipedia.net/") for g in got)
    assert not any("counterstrike" in str(c) for c in calls), "the CS wiki must not be asked"


def test_an_old_photo_on_the_valorant_page_itself_is_refused(tmp_path):
    """Liquipedia's image library is shared, so the VALORANT page can carry one."""
    fetch, _ = fake_liquipedia({
        "valorant": page("Subroza", id="Subroza", name="Yassine Taoufik", country="Morocco",
                         image="Subroza at DreamHack 2018.jpg"),
    }, ["Subroza at DreamHack 2018.jpg"])
    assert lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None).photos(SUBROZA, 2) == []


def test_a_same_handle_page_with_a_different_real_name_is_someone_else(tmp_path):
    fetch, _ = fake_liquipedia({
        "valorant": page("Subroza", id="Subroza", name="Yassine Taoufik", country="Morocco", image="TSM_Subroza.jpg"),
        "counterstrike": page("Subroza", id="Subroza", name="Somebody Else", country="Morocco", image="Other.jpg"),
    }, ["TSM_Subroza.jpg"])
    got = lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None).photos(SUBROZA, 2)
    assert [g["file"] for g in got] == ["TSM_Subroza.jpg"]


def test_the_wrong_country_or_handle_or_a_non_person_page_gives_nothing(tmp_path):
    for pages in (
        {"valorant": page("Subroza", id="Subroza", name="Y", country="France", image="a.jpg")},     # another country
        {"valorant": page("Subroza", id="Subroza2", name="Y", country="Morocco", image="a.jpg")},   # another handle
        {"valorant": page("Subroza", infobox="team", name="Y", country="Morocco", image="a.jpg")},  # a team page
        {"valorant": page("Subroza", infobox="", image="a.jpg")},                                  # disambiguation
    ):
        fetch, _ = fake_liquipedia(pages, ["a.jpg"])
        assert lp.LiquipediaPhotos(tmp_path / str(id(pages)), fetch=fetch, sleep=lambda s: None).photos(SUBROZA, 2) == []


def test_coaches_and_casters_count_as_people(tmp_path):
    fetch, _ = fake_liquipedia({"valorant": page("Sideshow", infobox="commentator", id="Sideshow", name="Josh Wilkinson",
                                                  country="United Kingdom", image="Sideshow 2026.jpg")}, ["Sideshow 2026.jpg"])
    person = {"handle": "Sideshow", "flag": lp.flag_of("United Kingdom")}
    assert [g["file"] for g in lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None).photos(person, 2)] == ["Sideshow 2026.jpg"]


def test_answers_are_cached_so_a_second_card_does_not_ask_again(tmp_path):
    fetch, calls = fake_liquipedia({"valorant": page("Subroza", id="Subroza", name="Y", country="Morocco", image="a.jpg")}, ["a.jpg"])
    photos = lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None)
    photos.photos(SUBROZA, 2)
    before = len(calls)
    photos.photos(SUBROZA, 2)
    assert len(calls) == before


def test_the_finder_uses_liquipedia_only_when_flickr_has_nothing(tmp_path, monkeypatch):
    from hermes_images import finder as fm
    roster = {"players": [{"handle": "Subroza", "flag": MA, "real_name": "Yassine Taoufik", "team": "", "aliases": ["subroza"]}], "teams": {}}
    # No curated set: this test is about the wiki fallback, and the real one on George's laptop would
    # otherwise answer first and the fallback would never run.
    monkeypatch.setenv("VQD_CURATED_PHOTOS", str(tmp_path / "no-curated-set"))
    f = fm.ImageFinder("key", roster, {"stars": {}}, workdir=tmp_path)
    monkeypatch.setattr(f, "_candidates_for_person", lambda person: ([], []))
    served = []

    class FakeLp:
        last_error = ""
        def photos(self, person, want):
            served.append(want)
            return [{"file": "TSM_Subroza.jpg", "wiki": "valorant", "page": "Subroza", "url": "u1"},
                    {"file": "Subroza BLAST.jpg", "wiki": "counterstrike", "page": "Subroza", "url": "u2"}]
        def download(self, photo, dest):
            from PIL import Image
            dest.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1400, 1000), "grey").save(dest, "JPEG")
            return dest
    f.liquipedia = FakeLp()
    result = f.for_quote("Subroza")
    assert result.complete and [i.account for i in result.images] == ["liquipedia", "liquipedia"]
    assert all(i.path.exists() for i in result.images)
    assert any("from Liquipedia" in w for w in result.warnings)


def test_a_page_whose_twitch_link_is_the_watched_channel_is_that_person(tmp_path):
    gb = lp.flag_of("United Kingdom")
    fetch, _ = fake_liquipedia({"valorant": page("Mini (British coach)", id="mini", name="Jacob Harris",
                                                  country="United Kingdom", twitch="coachmini", image="FNC Mini.jpg")},
                               ["FNC Mini.jpg"])
    mini = {"handle": "Coach Mini", "flag": gb, "aliases": ["coachmini", "coach mini"], "liquipedia_page": "Mini (British coach)"}
    assert [g["file"] for g in lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None).photos(mini, 2)] == ["FNC Mini.jpg"]
    # The same page for somebody whose handles and channel it does not name is refused.
    other = {"handle": "Coach Maxi", "flag": gb, "aliases": ["coachmaxi"], "liquipedia_page": "Mini (British coach)"}
    assert lp.LiquipediaPhotos(tmp_path / "b", fetch=fetch, sleep=lambda s: None).photos(other, 2) == []


def test_a_file_is_downloaded_once_for_every_card(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        return b"jpegbytes"
    photos = lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None)
    photo = {"file": "TSM_Subroza.jpg", "url": "https://liquipedia.net/commons/images/TSM_Subroza.jpg"}
    for i in range(4):
        assert photos.download(photo, tmp_path / f"card{i}.jpg")
    assert len(calls) == 1


def test_a_throttled_download_is_retried_once(tmp_path):
    answers = [RuntimeError("HTTP 429"), b"jpegbytes"]

    def fetch(url):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    photos = lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None)
    assert photos.download({"file": "a.jpg", "url": "u"}, tmp_path / "a.jpg")


def test_a_failed_lookup_is_not_cached_as_no_photos(tmp_path):
    good = {"valorant": page("Subroza", id="Subroza", name="Y", country="Morocco", image="a.jpg")}
    good_fetch, _ = fake_liquipedia(good, ["a.jpg"])
    state = {"down": True}

    def fetch(url):
        if state["down"]:
            raise RuntimeError("HTTP 429 Too Many Requests")
        return good_fetch(url)
    photos = lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None)
    assert photos.photos(SUBROZA, 2) == []
    state["down"] = False
    assert [g["file"] for g in photos.photos(SUBROZA, 2)] == ["a.jpg"]   # asked again, not read from a bad cache


# A photo of the right person from the wrong game is a wrong photo. Subroza's
# second card image came back as "Subroza at BLAST Pro Series Copenhagen 2019"
# — him, in his CS:GO career, on a VALORANT quote card. George, 20 September:
# "why are you taking them from when he played cs?".

import pytest

from hermes_images.liquipedia import photo_is_valorant_era


@pytest.mark.parametrize("file_name", [
    "Subroza at BLAST Pro Series Copenhagen 2019.jpg",
    "s1mple at IEM Katowice 2023.png",
    "player at ESL One Cologne 2019.jpg",
    "Someone at DreamHack Winter 2018.jpg",
    "Player at the FACEIT Major 2018.jpg",
    "Name Counter-Strike 2015.jpg",
])
def test_another_games_photo_is_refused(file_name):
    assert photo_is_valorant_era(file_name) is False


@pytest.mark.parametrize("file_name", [
    "TSM Subroza.jpg",
    "TenZ.png",
    "Derke at Champions 2022.jpg",
    "Boo at VCT 2024 Masters Madrid.jpg",
    "Mini British coach.jpg",
])
def test_a_valorant_era_photo_is_kept(file_name):
    assert photo_is_valorant_era(file_name) is True


def test_the_valorant_circuits_own_masters_is_not_read_as_another_game():
    """"Masters" and "Champions" belong to both circuits; only the year decides."""
    assert photo_is_valorant_era("Aspas at Masters Toronto 2025.jpg") is True





def test_a_cached_wrong_game_photo_is_dropped_on_read(tmp_path):
    """The cache outlives the rule that rejected the photo.

    Subroza's entry was written on 19 September, before the wrong-game rule
    existed. Without filtering cached answers too, his cards would carry the
    BLAST 2019 photo for another fortnight.
    """
    import json as _json

    cache = tmp_path / "lp-subroza.json"
    cache.write_text(_json.dumps([
        {"file": "Subroza at BLAST Pro Series Copenhagen 2019.jpg", "wiki": "counterstrike",
         "page": "Subroza", "url": "https://liquipedia.net/commons/images/blast.jpg"},
        {"file": "TSM Subroza.jpg", "wiki": "valorant", "page": "Subroza",
         "url": "https://liquipedia.net/commons/images/TSM_Subroza.jpg"},
    ]))

    def fetch(url):
        raise AssertionError("a usable cached answer must not re-ask Liquipedia")

    got = lp.LiquipediaPhotos(tmp_path, fetch=fetch, sleep=lambda s: None).photos(SUBROZA, 2)
    assert [g["file"] for g in got] == ["TSM Subroza.jpg"]


def test_the_desks_own_verified_photos_come_before_the_wiki(tmp_path, monkeypatch):
    """Subroza's curated set outranks the Liquipedia fallback.

    The wiki path takes whatever his page holds, in page order, with no memory of what went out
    yesterday — which is why his one portrait was on every card he ever had. The curated set is
    hand-verified and reserved through the rotation ledger, so it leads.
    """
    import json
    from PIL import Image as PILImage
    from hermes_images import finder as fm

    curated = tmp_path / "curated"
    (curated / "subroza").mkdir(parents=True)
    entries = []
    for name, shoot, taken in (("a", "shoot-one", "2022-05-01"), ("b", "shoot-two", "2021-07-31")):
        PILImage.new("RGB", (1000, 1400), "grey").save(curated / "subroza" / f"{name}.jpg", "JPEG")
        entries.append({"id": name, "file": f"subroza/{name}.jpg", "shoot": shoot, "taken": taken,
                        "source": "https://example.test", "credit": "test", "enabled": True})
    (curated / "manifest.json").write_text(json.dumps({"subroza": entries}))
    monkeypatch.setenv("VQD_CURATED_PHOTOS", str(curated))
    monkeypatch.setenv("VQD_PHOTO_ROTATION", str(tmp_path / "used.json"))

    roster = {"players": [{"handle": "Subroza", "flag": MA, "real_name": "Yassine Taoufik", "team": "", "aliases": ["subroza"]}], "teams": {}}
    f = fm.ImageFinder("key", roster, {"stars": {}}, workdir=tmp_path / "work")
    monkeypatch.setattr(f, "_candidates_for_person", lambda person: ([], []))
    monkeypatch.setattr("hermes_images.finder.faces.detect", lambda p: [])
    monkeypatch.setattr("hermes_images.finder.faces.crowded", lambda s: False)
    monkeypatch.setattr("hermes_images.finder.faces.faceless", lambda s: False)

    asked = []

    class FakeLp:
        last_error = ""
        def photos(self, person, want):
            asked.append(want)
            return []
        def download(self, photo, dest):
            return None
    f.liquipedia = FakeLp()

    result = f.for_quote("Subroza")
    assert [i.account for i in result.images] == ["curated", "curated"]
    # Two cards, two different sessions: the complaint that started this.
    assert len({i.photo_id for i in result.images}) == 2
    assert any("verified set" in w for w in result.warnings)
