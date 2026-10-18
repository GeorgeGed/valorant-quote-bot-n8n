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
    "omen", "brimstone", "astra", "harbor", "clove", "viper",
    # initiators
    "sova", "breach", "skye", "kayo", "fade", "gekko", "tejo", "hush",
    # sentinels
    "killjoy", "cypher", "sage", "chamber", "deadlock", "vyse",
)

# Spellings that appear in real copy but are not the canonical handle.
# "kay/o" is how Riot write it; "harbour" and "brim" are how people type them.
AGENT_VARIANTS: tuple[str, ...] = ("kay/o", "harbour", "brim")

# Everything a piece of copy might call an agent.
AGENT_NAMES: frozenset[str] = frozenset(AGENTS + AGENT_VARIANTS)


def alternation(extra: tuple[str, ...] = ()) -> str:
    """The agents as a regex alternation fragment, longest first.

    Longest first so "kay/o" is tried before "kayo" and a prefix never wins
    against the longer spelling it starts.
    """
    import re as _re

    names = sorted(set(AGENTS + AGENT_VARIANTS + extra), key=len, reverse=True)
    return "|".join(_re.escape(n).replace(r"/", r"/?") for n in names)
