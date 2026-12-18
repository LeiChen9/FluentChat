"""Pure media pipeline tests. Run: python3 tools/test_media.py"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from media_pipeline.jsonutil import parse_object  # noqa: E402
from media_pipeline.plan import validate_sequence  # noqa: E402
from media_pipeline.store import MediaStore  # noqa: E402

assert parse_object("```json\n{\"a\": 1}\n```") == {"a": 1}

store = MediaStore(os.path.join(tempfile.mkdtemp(), "store.json"))
entity = store.ensure_entity("persona-leo", "persona-leo/truck", "truck", "a worn food truck")
assert entity["status"] == "proposed"
store.add_asset({"id": "a1", "path": "/tmp/a1.png", "unit": "persona-leo"})
store.promote(["persona-leo/truck"], ["a1"])
assert store.references(["persona-leo/truck"]) == ["a1"]
try:
    store.add_asset({"id": "a1"})
except ValueError:
    pass
else:
    raise AssertionError("duplicate asset id was accepted")

t = time.localtime()
spec = {"unit": "persona-leo", "max_frames": 4,
        "now_ms": int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 23, 0, 0, 0, 0, -1)) * 1000)}
good = {
    "mode": "sequence",
    "envelope": "one Thursday in Portland",
    "scenes": [
        {"id": "morning", "time": "morning", "place": "the truck",
         "shots": [{"brief": "coffee on the counter", "new_info": "morning coffee",
                    "shot_type": "detail",
                    "entities": [{"id": "truck", "name": "truck", "description": ""}]}]},
        {"id": "night", "time": "night", "place": "the porch",
         "shots": [{"brief": "bass by a chair", "new_info": "evening bass",
                    "shot_type": "medium", "entities": []}]},
    ],
    "self_check": {"padding": "none", "plausible": "ok"},
}
plan = validate_sequence(good, spec, store)
assert len(plan["scenes"]) == 2
assert plan["scenes"][0]["shots"][0]["entities"][0]["id"] == "persona-leo/truck"
assert plan["scenes"][0]["shots"][0]["entities"][0]["name"] == "truck"

bad = {**good, "self_check": {"padding": "present", "plausible": "ok"}}
try:
    validate_sequence(bad, spec, store)
except ValueError:
    pass
else:
    raise AssertionError("padding was accepted")

bad2 = {**good, "scenes": [good["scenes"][0],
                          {**good["scenes"][1],
                           "shots": [{"brief": "x", "new_info": "morning coffee",
                                      "shot_type": "wide"}]}]}
try:
    validate_sequence(bad2, spec, store)
except ValueError:
    pass
else:
    raise AssertionError("repeated new_info was accepted")

print("MEDIA TEST PASS")
