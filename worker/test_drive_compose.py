"""The compose driver, tested without a browser.

The failures these lock down were all found on the real page:

  * pasting into a half-mounted Draft.js silently produced an empty tweet;
  * a retry loop appended instead of replacing — 279 characters became 837,
    the same card three times, and a naive check called it a success;
  * `execCommand('delete')` clears the box but leaves Draft.js unable to
    accept the paste that follows.

The invariant above all: `ready` is never true for a posted page.
"""

from __future__ import annotations

import json

import pytest

from drive_compose import drive


class FakeBrowser:
    """A composer that behaves like Draft.js: async paste, appends on repeat."""

    def __init__(self, ready_after=0, accepts_paste=True):
        self.text = ""
        self.attachments = 0
        self.url = "about:blank"
        self.posted = False
        self.calls = 0
        self.ready_after = ready_after
        self.accepts_paste = accepts_paste
        self.pending = None
        self.fills = 0

    # -- primitives handed to drive() ---------------------------------
    def goto_url(self, url):
        self.url = url

    def wait_for_load(self):
        pass

    def cdp(self, method, **kwargs):
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        if method == "DOM.querySelector":
            return {"nodeId": 2}
        if method == "DOM.setFileInputFiles":
            self.attachments = len(kwargs.get("files", []))
            return {}
        return {}

    def js(self, expression):
        # Readiness probe
        if "isContentEditable" in expression and "dispatched" not in expression:
            self.calls += 1
            return self.calls > self.ready_after
        # Fill
        if "dispatched" in expression:
            self.fills += 1
            if not self.accepts_paste:
                return json.dumps({"dispatched": False, "why": "not ready"})
            # Draft.js appends: this is the real behaviour that broke retries.
            payload = expression.split('data.setData(\'text/plain\', ')[1]
            text = json.loads(payload.split(');')[0])
            self.text += text
            return json.dumps({"dispatched": True})
        # Verify
        want = json.loads(expression.split("const want = norm(")[1].split(");")[0])
        return json.dumps({
            "stillInComposer": True,
            "textMatches": self.text.strip() == want.strip(),
            "charCount": len(self.text),
            "attachments": self.attachments,
            "url": self.url,
            "posted": self.posted,
        })


def make_plan(text="🎙️ FNS on PRX:\n\n\"They overheat.\"", images=("/a.jpg", "/b.jpg")):
    from compose_in_browser import js_fill_composer, js_verify_unsent
    from tweet_compose import COMPOSER, COMPOSE_URL
    return {
        "url": COMPOSE_URL,
        "text": text,
        "images": list(images),
        "fillJs": js_fill_composer(text),
        "verifyJs": js_verify_unsent(text),
        "composerSelector": COMPOSER,
    }


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """Zero the settle delays. The waits are for a real browser, not a fake."""
    import drive_compose
    monkeypatch.setattr(drive_compose, "PASTE_SETTLE", 0)
    monkeypatch.setattr(drive_compose, "UPLOAD_SETTLE", 0)


def run(browser, plan=None):
    plan = plan or make_plan()
    return drive(plan, browser.js, browser.goto_url, browser.wait_for_load, browser.cdp)


def test_happy_path_is_ready():
    browser = FakeBrowser()
    verdict = run(browser)
    assert verdict["ready"]
    assert verdict["textMatches"]
    assert verdict["attachments"] == 2
    assert not verdict["posted"]


def test_fills_exactly_once():
    """One paste per card. Draft.js appends, so a second fill duplicates it."""
    browser = FakeBrowser()
    run(browser)
    assert browser.fills == 1


def test_waits_for_the_composer_to_mount():
    """The empty-tweet bug: pasting before Draft.js is editable."""
    browser = FakeBrowser(ready_after=3)
    verdict = run(browser)
    assert verdict["ready"]
    assert browser.calls > 3


def test_gives_up_when_the_composer_never_mounts(monkeypatch):
    browser = FakeBrowser(ready_after=10_000)
    import drive_compose
    # monkeypatch, not assignment: a leaked global made the rest of the suite
    # sit through the real 15-second timeout.
    monkeypatch.setattr(drive_compose, "READY_TIMEOUT", 0.4)
    verdict = run(browser)
    assert not verdict["ready"]
    assert "never became editable" in verdict["why"]


def test_a_refused_paste_is_reported_not_retried():
    browser = FakeBrowser(accepts_paste=False)
    verdict = run(browser)
    assert not verdict["ready"]
    assert browser.fills == 1                   # no retry, no duplication


def test_never_ready_on_a_posted_page():
    """The one alarm that matters. Nothing here posts; if the page is on a
    status URL something is very wrong and it must not report success."""
    browser = FakeBrowser()
    browser.posted = True
    verdict = run(browser)
    assert not verdict["ready"]
    assert "ALARM" in verdict


def test_missing_attachment_is_not_ready():
    browser = FakeBrowser()
    plan = make_plan(images=("/a.jpg", "/b.jpg"))

    def half_upload(method, **kwargs):
        if method == "DOM.setFileInputFiles":
            browser.attachments = 1             # X accepted only one
            return {}
        return browser.cdp(method, **kwargs)

    verdict = drive(plan, browser.js, browser.goto_url, browser.wait_for_load, half_upload)
    assert not verdict["ready"]


def test_no_file_input_is_reported():
    browser = FakeBrowser()

    def no_input(method, **kwargs):
        if method == "DOM.querySelector":
            return {}
        return browser.cdp(method, **kwargs)

    verdict = drive(make_plan(), browser.js, browser.goto_url,
                    browser.wait_for_load, no_input)
    assert not verdict["ready"]
    assert "file input" in verdict["why"]
