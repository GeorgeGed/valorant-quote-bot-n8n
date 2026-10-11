"""The knowledge base must describe the code that actually exists.

A reference file that documents a function signature is a promise. When the
desk refactors, the promise silently breaks and whoever builds the news bot
inherits a lie — which is worse than no documentation, because they will trust
it.

So every reuse claim in knowledge/ARCHITECTURE.md is pinned here as a call.
These are deliberately shallow: they check the SHAPE of each API, not its
behaviour (the desk's own 710 tests cover behaviour). If one fails, the fix is
usually to update the markdown, not the code.

Writing these caught two errors in my own first draft: I documented
repair_team_names as repairing "sentinals" (it lives in a different table, on
purpose) and load_merged as returning one dict (it returns two).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
WORKER = REPO / "worker"
KNOWLEDGE = REPO / "knowledge"
sys.path.insert(0, str(WORKER))


# --------------------------------------------------------- the data files


def _load(name: str) -> dict:
    return json.loads((KNOWLEDGE / "data" / name).read_text(encoding="utf-8"))


def test_teams_data_matches_the_live_roster():
    """Generated data drifts. If this fails, regenerate it."""
    from editorial import load_roster

    published = _load("teams.json")["teams"]
    live = load_roster()["teams"]
    assert set(published) == set(live), "knowledge/data/teams.json is stale"


def test_every_team_records_whether_its_flag_is_a_placeholder():
    """🇪🇺 is a REGION placeholder in the source asset, not a nationality.

    Publishing it as a flag is the same class of error as the vlr.gg CSS bug
    that made a whole roster read as American.
    """
    teams = _load("teams.json")["teams"]
    placeholders = [k for k, v in teams.items() if v["flag_is_placeholder"]]
    assert placeholders, "expected the known 🇪🇺 entries to be marked"
    for code in placeholders:
        assert teams[code]["flag"] == "🇪🇺"


def test_the_placeholder_warning_names_the_affected_teams():
    """A warning nobody can act on is decoration."""
    meta = _load("teams.json")["_meta"]
    teams = _load("teams.json")["teams"]
    for code, team in teams.items():
        if team["flag_is_placeholder"]:
            assert code in meta["eu_placeholder_warning"]


def test_name_pitfalls_carries_the_agent_player_collisions():
    """Neon and skye are both agents and real players.

    A blanket exclusion of agent names would silently kill every genuine card
    about LEV's Neon and TS's skye — the editor caught this before it shipped.
    """
    collisions = _load("name_pitfalls.json")["agent_vs_player_collisions"]["collisions"]
    assert "Neon" in collisions
    assert "skye" in collisions
    assert "LEVIAT" in collisions["Neon"]["player"].upper()


def test_the_mangling_tables_are_documented_separately():
    """Two tables, on purpose: quote bodies vs your own prose."""
    import editorial
    import substance

    pitfalls = _load("name_pitfalls.json")["transcription_manglings"]
    assert set(pitfalls["teams"]) == set(editorial.TEAM_MANGLINGS)
    assert set(pitfalls["ambiguous"]["forms"]) == set(editorial.AMBIGUOUS_MANGLINGS)
    # The lead-in table is a different thing and must not be merged in.
    assert "sentinals" in substance.MANGLED_NAMES
    assert "sentinals" not in editorial.TEAM_MANGLINGS


def test_leviatan_is_spelled_correctly_everywhere_in_the_knowledge_base():
    """The org is Leviatán. 'Leviathan' is the English sea monster.

    It may appear as a documented ERROR, but never as the org's name.
    """
    for path in KNOWLEDGE.rglob("*.md"):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            if "Leviathan" not in line:
                continue
            lowered = line.lower()
            assert any(w in lowered for w in
                       ("error", "sea monster", "wrong", "mangl", "not ",
                        "alias", "incorrect", "leviatán")), \
                f"{path.name}: 'Leviathan' used as the org name: {line.strip()}"


# ------------------------------------------- the APIs ARCHITECTURE promises


def test_find_person_returns_a_verified_flag():
    from editorial import find_person

    person = find_person("FNS")
    assert person is not None
    assert person.flag_for_card() == "🇨🇦"


def test_an_unknown_person_is_not_guessed():
    """No flag beats a guessed flag."""
    from editorial import find_person

    assert find_person("definitelynotarealhandle") is None


def test_team_flag_uses_the_org_not_the_roster():
    """VARREL is a Yokohama org with a Korean lineup."""
    from editorial import team_flag

    assert team_flag("LEV") == "🇦🇷"
    assert team_flag("VARREL") == "🇯🇵"


def test_repair_team_names_takes_a_transcript_for_corroboration():
    from editorial import repair_team_names

    fixed, changes = repair_team_names("Leviathan won", "Leviatán won the map")
    assert "Leviatán" in fixed and changes


def test_repair_names_handles_lead_in_prose():
    from substance import repair_names

    fixed, changes = repair_names("sentinals looked strong")
    assert "Sentinels" in fixed and changes


def test_fix_team_casing_returns_text_and_changes():
    from card_polish import fix_team_casing

    fixed, changes = fix_team_casing("lev beat prx")
    assert fixed == "LEV beat PRX"
    assert len(changes) == 2


def test_on_topic_separates_valorant_from_everything_else():
    from substance import ON_TOPIC

    assert ON_TOPIC.search("VCT roster news")
    assert not ON_TOPIC.search("cooking dinner tonight")


def test_superlative_claim_catches_the_record_that_shipped():
    """'G2, who have never missed a final here' went out as evergreen."""
    from substance import SUPERLATIVE_CLAIM

    assert SUPERLATIVE_CLAIM.search("they have never missed a final")


def test_load_merged_returns_two_dicts():
    """Documented as a tuple because it IS one — my first draft said otherwise."""
    from image_roster import load_merged

    result = load_merged()
    assert isinstance(result, tuple) and len(result) == 2
    roster, stars = result
    assert "players" in roster


def test_safety_blocklists_are_present():
    import safety

    assert safety.SLUR_PATTERNS
    assert safety.ACCUSATION_PATTERNS
    assert safety.PRIVATE_PATTERNS


# ------------------------------------------------------------- the boundary


def test_the_desk_never_imports_the_news_bot():
    """One direction only: news -> worker.

    A cycle would let a change in the news bot break the unattended nightly
    run. This is the only structural guarantee that matters.
    """
    offenders = []
    for path in WORKER.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import news", "from news")):
                offenders.append(f"{path.name}: {stripped}")
    assert not offenders, "worker/ must not depend on news/:\n  " + "\n  ".join(offenders)


def test_knowledge_contains_no_code_that_the_desk_depends_on():
    """knowledge/ is data and prose. If the desk imported it, it would become
    load-bearing and could no longer be freely rewritten."""
    offenders = []
    for path in WORKER.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "from knowledge" in text or "import knowledge" in text:
            offenders.append(path.name)
    assert not offenders, f"worker/ imports knowledge/: {offenders}"
