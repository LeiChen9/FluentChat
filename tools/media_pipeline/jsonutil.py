"""Parse a JSON object out of a model reply."""
import json
import re


def parse_object(raw):
    text = (raw or "").strip()
    text = re.sub(r"^```[A-Za-z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
    except Exception:
        match = re.search(r"\{.*\}", text, re.S)
        obj = json.loads(match.group(0)) if match else {}
    if not isinstance(obj, dict):
        raise ValueError("model did not return a JSON object")
    return obj
