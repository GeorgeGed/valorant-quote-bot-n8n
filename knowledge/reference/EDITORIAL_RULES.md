# Editorial rules, and the failures that produced them

Every rule here exists because something shipped wrong. They are written as
rules first, with the incident underneath, because the incident is what makes
the rule stick.

This is the highest-value file in the repo for training a news bot. The data
files can be regenerated; this was paid for.

---

## 1. Assemble in code, never let the model write the artifact

The model returns **only** the fields it is uniquely able to judge — for the
quote desk: `exact_quote`, `lead_in`, `shelf_life`. Everything mechanical —
byline, flag, casing, credit line, layout — is composed by code from verified
data.

> *"The card is assembled in code, not by the model... This is why the format
> has never drifted across 320 cards."*

**For a news bot:** the model decides *what is newsworthy and how to phrase the
lead*. It does not decide how a team name is spelled, which flag to use, or
what the post looks like. Those come from `data/teams.json`.

A model asked to output a finished post will drift, and the drift is invisible
until someone counts.

---

## 2. Attribution is the highest-stakes failure

**Rule:** before publishing "X said Y", establish that the voice saying Y is
actually X.

**The incident:** five cards shipped with the wrong speaker. A co-stream
carries the broadcast, guests, and chat-reading through one microphone, and a
transcript cannot tell them apart. Every one of those cards passed a verbatim
audio match — the words *were* in the audio, just not in that person's mouth.

The tells were in the surrounding transcript the whole time:
- *"welcome back folks to the analysis den"* — 12 seconds before a quote
  attributed to Sliggy. It was the caster.
- *"Really cash out or not? … Back into the site"* — live play-by-play, not
  the streamer.
- *"Fair. I agree. Best of luck, bro"* — a second person in the conversation.
- *"Are you bored right now?"* — FNS reading his chat aloud.

**The fix that worked:** read a window of transcript around the quote and look
for second-voice signals. Critically, **hold the card for review — never drop
it.** A genuine take often sits right beside commentary, and only a human can
separate them.

**A narrowing lesson:** the first version flagged *"what do you think"* and
*"do you remember what happened"* — things a streamer says to their own chat
all night. It flagged two already-approved cards. The signal has to require a
**second person present**, not merely a conversational phrase.

**For a news bot:** the same failure is quoting a reply as if it were the
original post, or attributing a leak to the account that amplified it.

---

## 3. Never infer a flag or nationality

**Rule:** a flag is emitted only when that person's nationality was checked
individually and a source recorded. No flag beats a guessed flag.

**The incident:** a CSS bug on vlr.gg once rendered an entire roster's flags as
American. Anything inferred from a team's region, or scraped from a rendering,
can be silently wrong for everyone at once.

**Corollaries:**
- The flag belongs to the **organisation**, not the current roster. VARREL is
  🇯🇵 (Yokohama org) with a Korean lineup.
- Nationality, not heritage. tarik is 🇺🇸 (born Brooklyn) of Turkish descent;
  ShahZaM is 🇺🇸 of Pakistani descent.
- **Self-identification wins.** Subroza is 🇲🇦 because his own X display name
  says so, over a database's primary-nationality field.
- 🇪🇺 in the source data is a **region placeholder, not a nationality**. Seven
  teams carry it. Karmine Corp was corrected to 🇫🇷 by hand.

---

## 4. Case names, never expand them

`prx` → `PRX`. Never `PRX` → `Paper Rex`. Which form the speaker used is part
of what they said.

`VALORANT` is all-caps — Riot's own styling. `Leviatán` keeps its accent.

**The incident:** `🎙️ FNS on Lev's chances to win Champions` shipped. The team
is LEV.

---

## 5. Repair only impossible spellings, and only in your own prose

**Rule:** a spelling that *cannot* be correct may be repaired in text you
wrote. A quotation is never silently rewritten.

- `sentinals` → `Sentinels` ✅ (impossible spelling)
- `fanatic` → `Fnatic` ❌ — "fanatic" is a real English word. This entry was
  added, then removed for violating the rule it belonged to.

**Two separate repair tables, and the distinction is the rule:**

| Table | Applies to | Why |
|---|---|---|
| `editorial.TEAM_MANGLINGS` (31) | **quote bodies**, corroborated | Words someone actually said |
| `substance.MANGLED_NAMES` (8) | **lead-ins only** | Prose the model wrote, not speech |

`sentinals` lives in the second table because it is repaired in *your* prose.
Do not merge these — the whole point is that a quotation is treated differently
from your own writing.

**The ambiguity case:** `leviathan` is both the org and an English sea monster.
It is repaired **only when the surrounding transcript independently mentions
Leviatán**. *"the leviathan in the ocean"* stays as spoken.

I got this wrong out loud: I described a transcript as hearing "Leviathan"
*correctly*. It had not — that is the sea monster. The org is **Leviatán**.

---

## 6. Every checkable superlative gets flagged, never auto-dropped

Any "first / most / only / never / best ever / record" claim → **VERIFY**, held
for a human, not discarded.

**The incident:** *"G2, who have never missed a final here"* shipped as
evergreen. A record claim is often the most interesting part of a take — the
answer is to check it, not to ban it.

For a news bot this is the single highest-risk sentence pattern, because it is
also the most retweetable.

---

## 7. Publishing is a human action

Nothing auto-posts. The pipeline composes a draft and puts it in front of a
person; approval is a separate, deliberate step.

Verify this against the **generated artifact**, not the source code — check
that no publish path exists in the thing that actually ships.

---

## 8. Prefer evergreen; reject running commentary

A publishable take is a **standalone judgement** — about a region, a meta, a
season, a team, a player. It survives being read tomorrow.

Running commentary (*"he's got the spike"*, *"that's a great retake"*) is
worthless out of context and is rejected in code.

**Substance floor, enforced mechanically:**
- names a specific subject (not a bare mood)
- makes a checkable claim
- is not a run-on, does not end mid-sentence
- is not garbled

---

## 9. Detect garbled transcription two ways

**Impossible spellings of known words** — `valerant`, `jewelist`, `duallist`.
A stream says "VALORANT" constantly; a stretch that renders it "Valerant" is a
stretch the transcriber lost, and the sentence around it is usually mangled too.

**Invented names** — the opposite failure, and it shipped: *"like, causey"*,
*"into fucking Brimsyio Q stack"*. These read as real players being addressed
until you go looking for the player. Detected as: used as a name, absent from
a 3,800-name roster, not English-shaped.

**Flag, do not drop.** A player signed last week is not in the roster either.

---

## 10. Idempotence is not optional

Any enrichment step will be run twice. The credit line was appended
unconditionally, so every rebuild added another `[Zellsis Stream, Aug 30]`.
It survived a full render before anyone noticed.

Every transform must be safe to re-apply. Test it five times, not twice.

---

## 11. Name the subject, or hold the card

A lead-in must identify **who or what** the card is about. These are not
subjects:

> "on a player thriving after moving to Europe"
> "on a team improving this split"
> "on someone leaving the roster"

That first one shipped. The editor's correction named him — **N4RRATE 🇺🇸**,
who had moved to KC — and the transcript had it all along: the chat question
being answered mentioned him, and the reply carried on "good luck to KC and
him at champs."

The gate was fooled because the subject check matched the bare word
`player`. A generic noun looks like a subject and identifies nobody. Worse,
the second photo comes from `about_person()` reading the lead-in, so an
unnamed subject also costs the card its picture of the person it is about.

A generic noun is fine when something concrete qualifies it — "Turkish
players in ranked", "VALORANT's player population" — because that names a
real group. Only a bare "a player" points at nothing.

**A card about an unnamed person is worse than no card.** It reads as
finished work.

## 12. Stop at a change of subject, not the first full stop

The same card ended at "so good for him" while the speaker kept going:

> "I'm happy for him. Sometimes things just don't work out, and that's okay."

Those were the warmest two sentences in the answer. If the next sentence is
still about the same person or question, it belongs in the quote.

## 13. A verbatim quote can still be unpublishable

Copying the transcript exactly is the rule — but if the transcript itself is
mangled, the quote is unusable. Three shapes, all caught in published cards:

| Shape | Example |
|---|---|
| Invented punctuation | `"in a while.!"` · `"no,!!"` |
| A missing word | `"they have so much useful"` |
| A run of fragments | `"Fun. Too fun."` |

The editor read the first two as "broken english" and "broken text". Verbatim
is a floor, not a licence: garble is worth copying only when the rest of the
quote is sound and a human can check one word against the audio.

---

## 14. Show more, block less

The editor's standing instruction:

> "It's better to give me more cards to select rather than less, always err on
> the side of giving me more cards than you think are necessary so I can pick
> them. Do not go too harsh here."

He reviews every card and nothing posts itself, so a filter that DROPS a
usable card is worse than one that shows a questionable one. Slurs and
accusations were hard blocks; they are now surfaced with a review flag,
because "I think they threw that series" is a real esports take and the
decision is his.

The unnamed-subject rule (11) works the same way: **flag, do not hold.** He
fixed the N4RRATE card by hand in seconds — but only because he could see it.

Measured over every card the desk has produced: holds fell from **28% to 10%**,
with the difference surfaced as flags.

---

## Hard blocks (never publish, no override)

Only what cannot be un-published or edited into shape:

- **Private information** — an address or phone number is a legal problem, not
  an editorial call
- Terms on the editor's explicit ban list
- Structurally unusable cards: empty, over-length, filler
- Family, faith, health
- Minors
- Scrim content (private practice)

**Slurs and accusations are NOT blocked** — they ship with a review flag. See
rule 14.

Profanity is **allowed** — this is a deliberate editorial choice for this
audience, not an oversight.

---

## The meta-lesson

Every rule above was learned by shipping something wrong and having a human
catch it. The bot that posts fastest is not the one that wins; the one that is
never confidently wrong in public is.

When a check fires, prefer **hold for review** over **drop**. Dropping is
invisible — you never learn what you lost. Holding is a queue someone can read.
