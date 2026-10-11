# Editorial rules

## Tweet format

Standard card:

```
🎙️ <player> <flag> on <specific thing>:

"<the hit>...

<the next beat>

<the last beat>"

[@credit]
```

Rules on the format:

* One quote per card. If two quotes need each other, make it a thread, not a longer card.
* The lead-in names what the quote is about, not who said it in general. "on why NRG keep changing comps" beats "talks about the season".
* The lead-in is short. Six words is the target, twelve is the hard ceiling. If it is carrying the opponent, the scoreline and the context, it is doing the quote's job — cut it back to the one thing the quote is about.
* The lead-in is precise. "the first seed" not "the seed", "the Icebox comp" not "the comp". A vague lead-in on a specific quote reads as though we did not watch it. The team goes in the lead-in when it matters, not as a prefix.
* Break the quote at every beat, not just once. Each paragraph is one thought, and short paragraphs read faster than one long one. One pair of quotation marks wraps the whole thing.
* Capitalise the first word of every sentence, and case proper nouns properly — Champs, Masters, Icebox, and player handles exactly as the roster spells them. Auto-captions lowercase everything and it looks careless on a card. Casing is presentation, not word choice, so this is not changing a word.
* Credit the source at the end, on one line, in square brackets: [@handle].
* Trim hard. The quote opens on the hit, never on the wind-up. "I think also lately we're training 100% better than how we used to train before and I think our practices were bad" opens on "I think our practices were bad" — everything before it is throat-clearing and goes. Cut from the middle too where it tightens the line; mark the cut with an ellipsis.
* Strip filler and discourse markers: uh, um, er, ah, "obviously", "I mean", "you know", "basically", "literally", "actually", "kind of", filler "like", and repeated stutters like "I I" or "he he". These carry no meaning and reading them back slows the quote down.
* Everything that survives is exactly what was said, in the order it was said. Never add a word, never swap one for another, never reorder, never fix grammar. Cutting is allowed; rewriting is not. If the sentence is still clumsy after the cuts, that is the speaker, and it stays.
* No emoji bullets. No hype punctuation. The quote carries it.
* Flags only when confirmed. A wrong flag is a correction.

## What makes a card quote

Rank candidates by these, in order:

1. A person saying something uncomfortable about themselves or their own team. Self-criticism outperforms everything. A coach naming his own failure beats any hot take.
2. A specific, falsifiable claim. "We understand the meta better than NRG and G2" travels because it can be proven wrong within a week.
3. A claim that contradicts a teammate, a coach, or the same person earlier. Internal disagreement on record is a story.
4. A vivid image in the speaker's own words. Metaphors, idioms, jokes. These survive out of context.
5. A number or a first. Records and thresholds are cheap for other outlets to cite, which is how they spread.

Generate generously. Every quote in a source that clears the bar goes in the draft,
ranked best first — I pick the card, not the pipeline. A quote you are unsure about
belongs lower down the list, not in the bin. This is not licence to pad: a
media-trained non-answer is still a reject.

Reject these:

* Standard media-trained deflection. "We just take it game by game."
* Compliments to an opponent with no edge.
* Anything that only makes sense with three sentences of setup.
* Callouts from voice comms VODs. Comms are evidence, not quotes. Use them to support a feature, never as a card.

## Attribution safety

* Never guess a speaker. If a transcript has two or more speakers and the labels do not track, output the quote with the speaker marked UNKNOWN and list it under Verify. A misattributed quote is worse than no quote.
* A video title naming the speaker is evidence, not a guess — clip channels title by who is talking. Combined with a single dominant first-person voice, that is enough to attribute at "probable" and send to Verify. UNKNOWN is for when the title names nobody, or two voices genuinely trade the answer.
* Never invent a quote to fill a gap. If the source is empty, unreadable or the audio cannot be transcribed, say so and stop.
* Auto-transcripts mangle names. Treat every name as unverified until checked against `roster.json`. Flag any name not in the roster.
* Distinguish what a person experienced from what they heard. "Stories I heard" is hearsay and cannot be used to corroborate a report.
* Clips playing inside a reaction video belong to the original speaker, not the reactor.

## Sourcing and tags

* `[SOURCES]` only for scoops broken first-hand. Never for official announcements, never for another outlet's reporting.
* Another outlet's story gets "per <outlet>" and a named credit in the first tweet, not the last.
* Official announcements get stated flat or "X announce".
* Rumours get "unlikely", "reportedly", or a plain RUMOR label, plus the caveat that nothing is decided.
* Machine-translated quotes get soft framing. Translate from the original language, never from an English relay.

## Do not post

Hard blocks. Output these under "Do not post" with a one-line reason, never as a draft.

* Any content sexualising, endangering or targeting a minor. No exceptions, no reframing.
* A person's mental health disclosure used as the hook. If someone mentions therapy, depression, crying, or a breakdown, it can appear as the closing note of a longer sympathetic piece. It never leads and it is never clipped alone.
* Self-harm references of any kind.
* A player's family, faith or health used as a card.
* Trash talk that the speaker retracts in the same interview.
* Manufactured drama where the speaker states they are farming clips.
* Anything pulled from a scrim stream beyond a general meta opinion. Scrims are semi-private by convention.
* A vulnerable admission from a person visibly in distress, even when public.
* Personal appearance dunks.

## Client care

* Sentinels and Polymarket are clients. Their news gets warm, factual framing. Never pile on.
* A rival's shot at a client can be posted, but flag it so I can decide.
* Betting or gambling-adjacent outlets get credited normally. Note the relationship when the outlet is one a client funds.
* Never post market odds as the hook. Odds are garnish at the end, never the lead.
* Volume check before quoting any market move. A spike on thin volume is not a story.

## Numbers

* Percentage points and percent increases are different. State points by default. If using percent increase, show the base.
* Any "first", "most", "only" or "record" claim goes under Verify, always, with the specific thing to check.
* Never carry over an error from a source article. Check the stage, the event name and the date.

## Cross-referencing

Read `threads.json` and check every new source against running storylines. Output the specific prior quote a new one pairs with, not a general theme. A pairing where two people contradict each other is worth more than a third voice agreeing.

Add a new thread when three independent sources land on the same point.

## Images

Every quote card ships with images. The card is not finished without them.

* **Exactly two images per card.** Not one, not three. Two.
* **Every image is 5:7.** No exceptions and no fallback ratio — the pipeline crops to 5:7 whatever the source was.
* About 20% empty space at the top when a person is in frame.
* **The person being quoted is centred.** Not merely inside the frame — centred.
* **A team image is one recognisable player of that team, in kit, centred.** The
  audience knows faces, and a single player crops to a real portrait. Who counts as
  recognisable is `config/stars.json`, then whoever Riot photograph most.
* A group shot is only used when the players stand close enough together to fit the
  frame. Spread across a stage, someone always gets cut — skip the photo instead.
  Never pad, never letterbox, never blur the edges to make a ratio.
* Never a single square.
* Both images must be of the person being quoted, **on their own**. Riot's caption
  lists everyone in frame; a caption naming more than one person is a group shot and
  is rejected outright. No crop rescues a group shot — the wrong face ends up centred.
* If there are not two solo photos, send **one large uncropped image** rather than two
  weak crops. If there is not even one, the card goes out with no image and says so.
* When the card is **about a team**, the second image is that team, not a second
  photo of the speaker. FNS on Paper Rex gets one FNS and one Paper Rex. A player
  discussing his own side is talking about himself, so that stays two of him.
* Never reuse a photo for the same person while an unused one exists. A streamer
  has a small pool of Riot photos, and the same face twice in a week looks like a
  template. Newest upload wins among the ones not used before.
* Search the account for the league the person actually appears at. A player's team
  gives the region; a coach, caster or streamer carries one in `roster.json`.
  Sliggy is EMEA, Zellsis is Americas, Dambi is Pacific.
* Video: 16:9 clips perform reliably.

## VCT Flickr

* Search by player handle and by real name, since photo captions use both.
* Prefer recent event photos over old ones.
* Check the licence on every image before it goes in the download list. Log the licence in the output. Do not assume reuse is permitted just because the image is public.
* Never use a photo of a different player from the one being quoted.
