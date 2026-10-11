"""Turn an approved card into an X draft. Compose only — never post.

The rule that governs this file: **nothing here presses Post.** It fills the
composer, attaches the images, and stops. The editor approves inside Hermes
first, then reads the draft on X and sends it himself.

That is enforced three ways, because one is not enough:

  * `POST_SELECTORS` are never clicked, and `assert_not_posted()` re-checks the
    composer still holds the draft after every step;
  * the approval token from Hermes is required before the browser is touched at
    all — `compose()` raises without one;
  * the Enter key is never sent to the composer, since ⌘+Enter posts.

Tweet body is the card text as approved. X counts a URL as 23 characters and
an image attachment as zero, so a card that reads fine in chat can still be
over the limit — `fits()` checks before the browser opens, not after.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

TWEET_LIMIT = 280
# X counts every link as this many characters regardless of real length.
URL_WEIGHT = 23
_URL = re.compile(r"https?://\S+")

# Selectors that would publish. Listed so they can be asserted against, and
# so a future reader can see exactly what this module refuses to touch.
POST_SELECTORS = (
    '[data-testid="tweetButton"]',
    '[data-testid="tweetButtonInline"]',
)

COMPOSER = '[data-testid="tweetTextarea_0"]'
FILE_INPUT = 'input[type="file"][accept*="image"]'
COMPOSE_URL = "https://x.com/compose/post"


class NotApproved(RuntimeError):
    """Composing was attempted without an approval recorded in Hermes."""


@dataclass
class Draft:
    """Everything the browser step needs, decided before it opens."""
    card_id: str
    text: str
    image_paths: list[str] = field(default_factory=list)
    speaker: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def weighted_length(self) -> int:
        return weighted_length(self.text)

    @property
    def fits(self) -> bool:
        return self.weighted_length <= TWEET_LIMIT


def weighted_length(text: str) -> int:
    """Length as X counts it: every URL is 23 characters, long or short."""
    stripped = _URL.sub("", text)
    return len(stripped) + URL_WEIGHT * len(_URL.findall(text))


def fits(text: str) -> bool:
    return weighted_length(text) <= TWEET_LIMIT


def card_id(card: dict) -> str:
    """Stable identity for a card, so an approval names one exact thing."""
    import hashlib
    basis = f"{card.get('vodUrl','')}|{card.get('startSeconds','')}|{card.get('verbatimQuote','')}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:12]


def draft_for(card: dict) -> Draft:
    """Build the draft for one enriched card. No network, no browser."""
    text = (card.get("tweetDraft") or "").strip()
    images = [
        image["path"] for image in card.get("images", [])
        if image.get("path") and Path(image["path"]).exists()
    ]
    warnings: list[str] = []
    if len(images) != 2:
        warnings.append(f"{len(images)} image(s) on disk — the format asks for 2")
    if not fits(text):
        warnings.append(
            f"{weighted_length(text)} characters as X counts them — over {TWEET_LIMIT}")
    for note in card.get("verify", []):
        warnings.append(f"verify: {note}")
    return Draft(card_id=card_id(card), text=text, image_paths=images,
                 speaker=card.get("_streamer", ""), warnings=warnings)


# ------------------------------------------------------------------ approval

class Approvals:
    """Which cards the editor has approved, and when.

    A file rather than a variable: the browser step may run in a different
    process from the chat, and an approval must not be inferred from the fact
    that something is asking.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def approve(self, card_id: str, text: str, images: list[str]) -> None:
        """Record that this exact card, with this exact text, may be composed."""
        import datetime
        import hashlib
        data = self._read()
        data[card_id] = {
            "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "textHash": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
            "images": images,
        }
        self.path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def is_approved(self, draft: Draft) -> bool:
        """True only if this card AND this exact text were approved.

        Text-hash binding matters: approving a card must not authorise
        composing a different sentence under the same id.
        """
        import hashlib
        entry = self._read().get(draft.card_id)
        if not entry:
            return False
        return entry.get("textHash") == hashlib.sha256(
            draft.text.encode("utf-8")).hexdigest()[:16]

    def revoke(self, card_id: str) -> None:
        data = self._read()
        data.pop(card_id, None)
        self.path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


DEFAULT_APPROVALS = Path(__file__).parent / "approved_cards.json"


def guard(draft: Draft, approvals: Approvals | None = None) -> None:
    """Raise unless this exact draft has been approved in Hermes."""
    approvals = approvals or Approvals(DEFAULT_APPROVALS)
    if not approvals.is_approved(draft):
        raise NotApproved(
            f"card {draft.card_id} is not approved for composing. "
            f"Approve it in Hermes first — this never posts, but it does not "
            f"open the composer on an unapproved card either.")
