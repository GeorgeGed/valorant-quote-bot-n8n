"""Fill the X composer with an approved card. Never sends it.

Run:
    python worker/compose_in_browser.py /tmp/v3.json --card 3

What it does, in order:
  1. refuses to start unless the card is approved in Hermes (`tweet_compose.guard`)
  2. opens https://x.com/compose/post
  3. types the card text into the composer
  4. attaches both images through the file input
  5. verifies the draft is present and UNSENT, then stops

The last step is the point. The editor reads the draft on X and presses Post
himself; nothing in this file does. ⌘+Enter is never sent, no publish button is
ever clicked, and `verify_unsent()` confirms the composer still holds the text
after the attachments land.

This module prints a plan and the JS the driver should run; the browser itself
is driven by the caller (Hermes's browser tool), because that is where the
logged-in session lives.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from tweet_compose import (  # noqa: E402
    COMPOSE_URL,
    COMPOSER,
    FILE_INPUT,
    Approvals,
    DEFAULT_APPROVALS,
    draft_for,
    guard,
)


def js_fill_composer(text: str) -> str:
    """JS that types the draft into X's composer.

    X uses a Draft.js contenteditable, which ignores a plain value assignment —
    it only reacts to real input events. Pasting via a ClipboardEvent is the
    one approach that survives their re-render, and it keeps line breaks.

    Note on timing: Draft.js applies the paste asynchronously, so the box is
    still empty when this function returns. It deliberately reports only that
    the paste was DISPATCHED — whether the text actually landed is answered by
    `js_verify_unsent` after a short wait. An earlier version compared in the
    same tick and always read empty, which made a working fill look broken and
    drove a retry loop that pasted the card three times into one tweet.

    Note on clearing: `execCommand('delete')` empties the box but leaves
    Draft.js in a state where the NEXT paste is silently dropped — measured,
    not guessed. So a stale draft is replaced by selecting it and letting the
    paste overwrite the selection, which is what a person pressing ⌘A then ⌘V
    does.
    """
    payload = json.dumps(text)
    return """(() => {
  const box = document.querySelector(%s);
  if (!box) return JSON.stringify({dispatched: false, why: 'composer not found'});
  if (!box.isContentEditable) return JSON.stringify({dispatched: false, why: 'not ready'});
  box.focus();
  // Select any existing draft so the paste replaces it. Do NOT delete first:
  // that leaves Draft.js unable to accept the paste that follows.
  document.execCommand('selectAll', false, null);
  const data = new DataTransfer();
  data.setData('text/plain', %s);
  box.dispatchEvent(new ClipboardEvent('paste', {
    clipboardData: data, bubbles: true, cancelable: true,
  }));
  return JSON.stringify({dispatched: true});
})()""" % (json.dumps(COMPOSER), payload)


def js_verify_unsent(expected: str) -> str:
    """JS that proves the draft is still sitting in the composer, unsent.

    Three things must hold: the composer still exists, it holds our exact
    words, and the page has not navigated to a posted tweet.

    Blank lines are normalised before comparing. Draft.js wraps each paragraph
    in its own block, so reading it back yields one more newline per break
    than was sent — a rendering artifact, not a difference in content.
    """
    payload = json.dumps(expected)
    return """(() => {
  const box = document.querySelector(%s);
  const norm = s => (s || '').replace(/\\n{2,}/g, '\\n\\n').trim();
  const got = norm(box ? box.innerText : '');
  const want = norm(%s);
  return JSON.stringify({
    stillInComposer: !!box,
    textMatches: got === want,
    charCount: got.length,
    attachments: document.querySelectorAll('[data-testid="attachments"] img').length,
    url: location.href,
    posted: location.pathname.includes('/status/'),
  });
})()""" % (json.dumps(COMPOSER), payload)


def plan(card: dict, approvals: Approvals | None = None) -> dict:
    """The full compose plan for one card. Raises if it is not approved."""
    if card.get("voiceUnverified"):
        raise ValueError("voice is unverified; listen and clear the hold before composing")
    draft = draft_for(card)
    guard(draft, approvals)
    if not draft.fits:
        raise ValueError(
            f"draft is {draft.weighted_length} characters as X counts them; "
            f"trim it before composing")
    return {
        "cardId": draft.card_id,
        "url": COMPOSE_URL,
        "text": draft.text,
        "images": draft.image_paths,
        "fillJs": js_fill_composer(draft.text),
        "verifyJs": js_verify_unsent(draft.text),
        "fileInput": FILE_INPUT,
        "warnings": draft.warnings,
        "postingIsDisabled": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch")
    parser.add_argument("--card", type=int, required=True,
                        help="1-based index into the batch")
    parser.add_argument("--approve", action="store_true",
                        help="record approval for this card, then print the plan")
    parser.add_argument("--approvals", default=str(DEFAULT_APPROVALS))
    args = parser.parse_args()

    data = json.loads(Path(args.batch).read_text(encoding="utf-8"))
    cards = data["quotes"]
    if not 1 <= args.card <= len(cards):
        print(f"card {args.card} is out of range (1..{len(cards)})", file=sys.stderr)
        return 2
    card = cards[args.card - 1]

    store = Approvals(Path(args.approvals))
    if args.approve:
        draft = draft_for(card)
        store.approve(draft.card_id, draft.text, draft.image_paths)
        # stderr: stdout is the plan, and a status line in it is invalid JSON.
        print(f"approved {draft.card_id}", file=sys.stderr)

    try:
        built = plan(card, store)
    except Exception as exc:  # noqa: BLE001 - surfaced to the operator
        print(f"cannot compose: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(built, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
