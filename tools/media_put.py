"""Upload a reviewed media asset to R2.

Usage: python3 tools/media_put.py <id> <file> [mime] [meta.json]
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from media_pipeline.publish import put_object, put_text  # noqa: E402

ID = re.compile(r"[A-Za-z0-9_-]{4,64}")


def main():
    if len(sys.argv) < 3:
        raise SystemExit("usage: media_put.py <id> <file> [mime] [meta.json]")
    media_id, path = sys.argv[1], sys.argv[2]
    mime = sys.argv[3] if len(sys.argv) > 3 else "image/jpeg"
    meta = sys.argv[4] if len(sys.argv) > 4 else None
    if not ID.fullmatch(media_id) or not os.path.isfile(path):
        raise SystemExit("bad id or file")
    put_object("media/" + media_id, path, mime)
    put_text("media/" + media_id + ".type", mime)
    if meta:
        put_object("media/" + media_id + ".json", meta, "application/json")


if __name__ == "__main__":
    main()
