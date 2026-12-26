"""Teams and agents the speech-to-text writes wrongly (George, 26 Dec 2026: "why is LOUD spelt wrong?").

Three cards of that day said "L0ud". The same week's cards also had "They should buff Mix" (Miks),
"Remember when Teho had brim ult" (Tejo) and "Gecko is better than Teo"."""
import pytest

import editorial
from audit import correction_pair, trusted_quote_repairs


@pytest.mark.parametrize("said, printed", [
    ("I thought this new L0ud roster looks very promising.", "I thought this new LOUD roster looks very promising."),
    ("L0ud's ceiling after losses", "LOUD's ceiling after losses"),
    ("S3ntinels beat H3retics and G1ants", "Sentinels beat Heretics and Giants"),
])
def test_a_team_written_with_digits_is_read_back(said, printed):
    text, notes = editorial.repair_team_names(said, "")
    assert text == printed
    assert notes and all(correction_pair(n) for n in notes)


@pytest.mark.parametrize("said", [
    "L0udly had 30 kills",                          # a real player
    "100T, G2 and T1 are in the same group",        # teams with a digit of their own
    "ANGE1 and Demon1 on 100k viewers, 350RR, a 1v5",
    "n4rrate and t3xture went 13-11",
])
def test_a_real_name_with_a_digit_is_left_alone(said):
    assert editorial.repair_digit_teams(said) == (said, [])


@pytest.mark.parametrize("said, printed", [
    ("They should buff Mix, chat. I don't think I've ever seen Mix in ranked, even when Mix first came out.",
     "They should buff Miks, chat. I don't think I've ever seen Miks in ranked, even when Miks first came out."),
    ("Remember when Teho had brim ult every 30 seconds?", "Remember when Tejo had brim ult every 30 seconds?"),
    ("I think Teo ever gonna be back in the meta.", "I think Tejo ever gonna be back in the meta."),
    ("Did he say Gecko is better than Teo? Bro.  Yoru though.", "Did he say Gekko is better than Tejo? Bro.  Yoru though."),
    ("They nerfed Vice so hard.", "They nerfed Vyse so hard."),
])
def test_an_agent_written_as_another_word_is_put_right(said, printed):
    text, notes = editorial.repair_vocabulary(said)
    assert text == printed
    assert notes and all(correction_pair(n) for n in notes)


@pytest.mark.parametrize("said", [
    "The mix ups aren't insane, but defense you do have some options.",
    "He does this to mix everything up. Mix it up a bit.",
    "I was watching Miami Vice, and vice versa.",
    "My friend Teo came over for Christmas.",
    "There's a gecko in my room.",
    "It's a good mix of players, and they play mix comps.",
])
def test_an_ordinary_word_is_not_an_agent(said):
    assert editorial.repair_agent_names(said) == (said, [])


def test_the_lead_in_is_judged_with_its_quote():
    assert editorial.repair_agent_names("Riot needing to buff Mix") == ("Riot needing to buff Miks", ["Mix → Miks"])
    assert editorial.repair_agent_names("Mix feeling weak") == ("Mix feeling weak", [])
    assert editorial.repair_agent_names("Mix feeling weak", "They should buff Miks")[0] == "Miks feeling weak"
    assert editorial.repair_agent_names("Teo on Pearl", "I can see it being meta")[0] == "Tejo on Pearl"
    assert editorial.repair_agent_names("Teo joining the stream", "He's my brother")[0] == "Teo joining the stream"


@pytest.mark.parametrize("said, printed", [
    ("Who's roster we should look to after roster mania?", "Whose roster we should look to after roster mania?"),
    ("who's fault is that", "whose fault is that"),
    ("Who's on the roster? Who's teaming with him?", "Who's on the roster? Who's teaming with him?"),
])
def test_whose(said, printed):
    assert editorial.repair_homophones(said)[0] == printed


def test_the_auditor_makes_the_same_repairs():
    raw = "They should buff Mix. Who's roster is it, L0ud or not?"
    body, declared, _ = trusted_quote_repairs(raw, raw, "Riot needing to buff Mix")
    assert body == "They should buff Miks. Whose roster is it, LOUD or not?"
    assert declared == {("mix", "miks"), ("who's", "whose"), ("l0ud", "loud")}


def test_the_new_agents_are_known_and_are_nobodys_handle():
    from agents import AGENT_NAMES
    for name in ("miks", "veto"):
        assert name in AGENT_NAMES and editorial.find_person(name) is None


def test_the_pronoun_is_a_capital_and_nothing_else_is_touched():
    """26 Dec 2026, Timotino on SEN: a stretch the transcriber returned with no capitals."""
    raw = "like it's probably on us because i didn't know, i'm sure i've said it, so i'll i"
    assert editorial.capital_i(raw) == \
        "like it's probably on us because I didn't know, I'm sure I've said it, so I'll I"
    for same in ("i.e. the smokes", "Boo-i", "polymarket.com/i", "@i", "Wi-Fi", "iZu and Kai", "", "don't"):
        assert editorial.capital_i(same) == same
    card = editorial.compose_card(speaker="Sliggy", lead_in="the qualifier", source_name="Sliggy Stream",
                                  quote="honestly i dont think i will watch it and i'm fine with that")
    assert "Honestly I dont think I will watch it and I'm fine with that" in card.text.replace("\n\n", " ")

