"""Drive the X composer for one approved card. Fill once, verify, stop.

    python worker/drive_compose.py /tmp/v3.json --card 12

Prints a JSON verdict. `ready` is true only when the composer holds the exact
approved text, both images are attached, and the page has NOT navigated to a
posted tweet.

Why fill exactly once: Draft.js applies a paste asynchronously and appends
across its internal blocks, so a retry loop silently produces the card two or
three times in one tweet — measured at 279 -> 837 characters. The paste is
reliable when the composer is ready; the correct response to a failed fill is
to reload the page and start over, never to paste again on top.

Nothing here can publish. There is no click on a post button and ⌘+Enter is
never sent; `verify` asserts the draft is still unsent before reporting.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from compose_in_browser import plan as build_plan  # noqa: E402
from tweet_compose import Approvals, DEFAULT_APPROVALS  # noqa: E402

PASTE_SETTLE = 1.5      # seconds for Draft.js to apply the paste
UPLOAD_SETTLE = 5.0     # seconds for X to accept both attachments
READY_TIMEOUT = 15.0    # seconds to wait for the composer to mount


def _settle(seconds: float) -> None:
    """Sleep, unless a caller has zeroed the waits (tests)."""
    if seconds > 0:
        time.sleep(seconds)


def drive(built: dict, js, goto_url, wait_for_load, cdp) -> dict:
    """Fill the composer for one card. Returns the verification verdict.

    The browser primitives are passed in so this is testable without a
    browser, and so it works from whichever driver has the logged-in session.
    """
    goto_url(built["url"])
    wait_for_load()

    # Wait for the composer to be genuinely editable. Pasting into a
    # half-mounted Draft.js is where the empty-box failures came from.
    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        ready = js("""(() => {const b=document.querySelector('%s');
                       return !!(b && b.isContentEditable);})()""" % built["composerSelector"])
        if ready:
            break
        _settle(0.5)
    else:
        return {"ready": False, "why": "composer never became editable"}

    dispatched = json.loads(js(built["fillJs"]))
    if not dispatched.get("dispatched"):
        return {"ready": False, "why": dispatched.get("why", "paste not dispatched")}
    _settle(PASTE_SETTLE)

    if built["images"]:
        root = cdp("DOM.getDocument")["root"]["nodeId"]
        found = cdp("DOM.querySelector", nodeId=root, selector='input[type="file"]')
        if not found.get("nodeId"):
            return {"ready": False, "why": "no file input on the compose page"}
        cdp("DOM.setFileInputFiles", files=built["images"], nodeId=found["nodeId"])
        _settle(UPLOAD_SETTLE)

    verdict = json.loads(js(built["verifyJs"]))
    verdict["ready"] = bool(
        verdict.get("textMatches")
        and verdict.get("attachments") == len(built["images"])
        and not verdict.get("posted")
    )
    if verdict.get("posted"):
        # Should be unreachable: nothing here posts. If it ever fires, the
        # page navigated on its own and that is worth shouting about.
        verdict["ALARM"] = "page is on a posted tweet — investigate before composing again"
    return verdict


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch")
    parser.add_argument("--card", type=int, required=True)
    parser.add_argument("--approvals", default=str(DEFAULT_APPROVALS))
    args = parser.parse_args()

    data = json.loads(Path(args.batch).read_text(encoding="utf-8"))
    card = data["quotes"][args.card - 1]
    built = build_plan(card, Approvals(Path(args.approvals)))
    from tweet_compose import COMPOSER
    built["composerSelector"] = COMPOSER
    print(json.dumps(built, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
