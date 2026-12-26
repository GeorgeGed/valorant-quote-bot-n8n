"""The VALORANT agent roster, in one place.

Riot ships an agent every few months and the desk had the list written out
FOUR times, in four formats, in three files:

    substance.NAMES_A_SUBJECT   a take naming only the agent counted as naming
                                nobody, and the card was rejected
    substance.VALORANT_TERMS    the take read as off-topic
    enrich_cards._AGENT_ONLY    the agent's name was looked up as a player
    editorial.NOT_A_NAME_VOCABULARY
                                every card carrying the name got "not in
                                roster.json — confirm it is a real name"

Nothing tied them together, so each went stale on its own and the only symptom
was cards quietly going missing. Hush shipped on 18 October 2026 and was in
none of them: FNS's whole clip about the new agent was talking about somebody
the desk had never heard of.

Add a new agent HERE and nowhere else.

Agents are game characters, not people. Before adding one, check the handle is
not also a player's — `editorial.find_person(name)` must return None, or the
name belongs in the roster instead and `_AGENT_ONLY` would hide a real person.
"""

from __future__ import annotations

# Canonical handles, lowercase, in release order within each role.
AGENTS: tuple[str, ...] = (
    # duelists
    "jett", "raze", "neon", "yoru", "phoenix", "reyna", "iso", "waylay",
    # controllers
    "omen", "brimstone", "astra", "harbor", "clove", "viper", "miks",
    # initiators
    "sova", "breach", "skye", "kayo", "fade", "gekko", "tejo", "hush",
    # sentinels
    "killjoy", "cypher", "sage", "chamber", "deadlock", "vyse", "veto",
)

# Spellings that appear in real copy but are not the canonical handle.
# "kay/o" is how Riot write it; "harbour" and "brim" are how people type them.
AGENT_VARIANTS: tuple[str, ...] = ("kay/o", "harbour", "brim")

# Everything a piece of copy might call an agent.
AGENT_NAMES: frozenset[str] = frozenset(AGENTS + AGENT_VARIANTS)


# The maps and the guns, on the same footing as the agents above and for the
# same measured reason. Each list was written out THREE times — collect_batches
# .NAMED_MAP / .GUN_NAME, substance.VALORANT_TERMS and
# editorial.NOT_A_NAME_VOCABULARY — and they agree today only by luck: two of
# the three still carry "summit", which has never been a VALORANT map, and none
# of them carries the knife.
MAPS: tuple[str, ...] = (
    "ascent", "bind", "breeze", "fracture", "haven", "icebox", "lotus",
    "pearl", "split", "sunset", "abyss", "corrode",
)
GUNS: tuple[str, ...] = (
    "classic", "shorty", "frenzy", "ghost", "sheriff", "stinger", "spectre",
    "bucky", "judge", "bulldog", "guardian", "phantom", "vandal", "marshal",
    "outlaw", "operator", "ares", "odin",
    # The Warden: in none of the lists on 8 Dec 2026, when 8 of the week's
    # balance takes about it ("I don't think they should touch the warden
    # anymore") were still dropped as not about VALORANT.
    "warden",
)


def _loose_fold(name: str) -> str:
    """enrich_cards._loose, minus the Finnish J rule which no agent needs.

    Whisper doubles and undoubles letters and swaps the consonants that sound
    alike, so "Gecko" and "Gekko" both fold to "geko" while Jett and Yoru stay
    themselves. Duplicated rather than imported because editorial imports this
    module and enrich_cards imports editorial.
    """
    import re as _re

    text = _re.sub(r"[^a-z0-9]", "", str(name).lower())
    text = (text.replace("ph", "f").replace("ck", "k").replace("c", "k")
                .replace("z", "s").replace("w", "v"))
    return _re.sub(r"(.)\1+", r"\1", text)


# folded spelling -> (what to call it, what kind of thing it is). The index the
# name rails consult to answer "this is not a player at all".
THINGS_BY_FOLD: dict[str, tuple[str, str]] = {}
for _n in AGENTS:
    THINGS_BY_FOLD[_loose_fold(_n)] = ("KAY/O" if _n == "kayo" else _n.title(),
                                       "agent")
for _n in MAPS:
    THINGS_BY_FOLD[_loose_fold(_n)] = (_n.title(), "map")
for _n in GUNS:
    THINGS_BY_FOLD[_loose_fold(_n)] = (_n.title(), "weapon")
del _n


def misheard_thing(word: str) -> tuple[str, str]:
    """(canonical, kind) when `word` is a mis-spelling of an agent, map or gun.

    ("", "") for a word that is not one, and for the canonical spelling itself —
    a card that says "Gekko" is correct and must draw no note.

    Equality on the fold, never a ratio: a difflib near-miss against this list
    was measured over the 502 archived bodies and is wrong more often than right
    at every threshold that reaches today's cases. Measured cost of this
    function: 0 of 165 flagged tokens over that corpus, 0 vocabulary words, and
    2 of the 4120 roster spellings ('geekkooo' and 'jet'), both of which the
    roster check upstream clears before this is ever consulted.
    """
    found = THINGS_BY_FOLD.get(_loose_fold(word))
    if not found:
        return "", ""
    if word.lower() in (found[0].lower(), found[0].lower().replace("/", "")):
        return "", ""  # the canonical spelling, which is not a mangling
    return found


def alternation(extra: tuple[str, ...] = ()) -> str:
    """The agents as a regex alternation fragment, longest first.

    Longest first so "kay/o" is tried before "kayo" and a prefix never wins
    against the longer spelling it starts.
    """
    import re as _re

    names = sorted(set(AGENTS + AGENT_VARIANTS + extra), key=len, reverse=True)
    return "|".join(_re.escape(n).replace(r"/", r"/?") for n in names)
