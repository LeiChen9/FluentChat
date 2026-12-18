"""Sticker catalogue shared by the Worker and the offline sticker generator."""

_RAW = (
    ("tired", "tired", "tired"),
    ("ok", "ok", "agree"),
    ("no-way", "no way", "shocked"),
    ("same", "same", "relate"),
    ("hmm", "hmm", "thinking"),
    ("yay", "yay", "happy"),
    ("sure", "sure", "agree"),
    ("yes", "yes", "yes"),
    ("nope", "nope", "no"),
    ("maybe", "maybe", "unsure"),
    ("really", "really?", "doubt"),
    ("what", "what", "confused"),
    ("wait", "wait", "pause"),
    ("lol", "lol", "laugh"),
    ("nice", "nice", "approve"),
    ("aww", "aww", "touched"),
    ("oops", "oops", "mistake"),
    ("sorry", "sorry", "apology"),
    ("thanks", "thanks", "gratitude"),
    ("yikes", "yikes", "awkward"),
    ("oof", "oof", "sympathy"),
    ("brb", "brb", "away"),
    ("good-night", "good night", "night"),
    ("bye", "bye", "bye"),
)

STICKERS = [{"id": i, "text": t, "mood": m} for i, t, m in _RAW]
STICKER_IDS = {s["id"] for s in STICKERS}
