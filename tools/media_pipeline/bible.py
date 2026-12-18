"""Read a persona's media bible and voice prompt."""
import json
import os

from .config import ROOT

CONTACTS = os.path.join(ROOT, "site", "assets", "contacts")


def persona_dir(unit):
    base = unit[8:] if unit.startswith("persona-") else unit
    for name in os.listdir(CONTACTS):
        if name.lower() == base.lower():
            return os.path.join(CONTACTS, name)
    raise FileNotFoundError("no contact directory for %s" % unit)


def load_bible(unit):
    path = os.path.join(persona_dir(unit), "media_bible.json")
    with open(path) as f:
        bible = json.load(f)
    if not bible.get("appearance") or not bible.get("visual_style"):
        raise ValueError("%s is missing appearance or visual_style" % path)
    bible["unit"] = unit
    return bible


def load_persona(unit):
    path = os.path.join(persona_dir(unit), "persona.md")
    with open(path) as f:
        return f.read().strip()
