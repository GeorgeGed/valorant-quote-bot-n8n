"""Worker tests use the root-level hermetic database fixture."""

import os

# Tests never read the published decks over the network (panel_answers.deck_cards); a test that
# wants them passes its own days and fetch.
os.environ.setdefault("VQD_DECK_REPEAT_DAYS", "0")
