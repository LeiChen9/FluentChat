"""Offline media pipeline CLI.

Usage:
  python3 tools/media_gen.py <spec.json> [--out DIR] [--store PATH]
                             [--dry-run] [--publish]
"""
import argparse
import json
import os
import re
import sys
import time

from media_pipeline.api import Agnes
from media_pipeline.bible import load_bible
from media_pipeline.config import DEFAULT_STORE, ROOT
from media_pipeline.plan import generate_plan, validate_sequence
from media_pipeline.publish import publish_post
from media_pipeline.render import render_post
from media_pipeline.review import review_post
from media_pipeline.store import MediaStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("spec")
    parser.add_argument("--out", default="")
    parser.add_argument("--store", default=DEFAULT_STORE)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--publish", action="store_true")
    args = parser.parse_args()

    with open(args.spec) as f:
        spec = json.load(f)
    if not spec.get("unit"):
        raise SystemExit("spec.unit is required")
    bible = load_bible(spec["unit"])
    store = MediaStore(args.store)
    agnes = Agnes()
    if spec.get("plan"):
        raw = spec["plan"]
        plan = validate_sequence(
            {"mode": "sequence", "envelope": raw.get("envelope"),
             "summary": raw.get("summary"), "scenes": raw.get("scenes"),
             "self_check": raw.get("self_check")
             or {"padding": "none", "plausible": "ok"}},
            spec, store)
        plan["caption"] = str(raw.get("caption") or "").strip()
        if not plan["caption"]:
            raise SystemExit("plan.caption is required")
    else:
        plan = generate_plan(agnes, spec, bible, store)

    print("caption: %s" % plan["caption"])
    index = 0
    for scene in plan["scenes"]:
        print("scene %s (%s, %s)" % (scene["id"], scene["time"], scene["place"]))
        for shot in scene["shots"]:
            index += 1
            print("shot %d [%s]: %s" % (index, shot["shot_type"], shot["brief"]))
    if args.dry_run:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return

    run_id = spec.get("run_id") or time.strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", str(spec.get("slug") or run_id))
    outdir = args.out or os.path.join(ROOT, "var", "media", spec["unit"], slug)
    assets = render_post(agnes, spec, bible, store, plan, outdir)
    review = review_post(agnes, spec, bible, plan, assets)
    manifest = {"spec": spec, "plan": plan, "assets": assets,
                "review": review, "generated_at": int(time.time() * 1000)}
    with open(os.path.join(outdir, "post.json"), "w") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)
    print("review: %s" % json.dumps(
        {"passed": review["passed"], "scores": review.get("scores"),
         "problems": review.get("problems")}, ensure_ascii=False))
    print("manifest: %s" % os.path.join(outdir, "post.json"))
    if not review["passed"]:
        print("review failed; nothing published")
        sys.exit(1)
    if args.publish:
        moment_id = publish_post(store, spec, plan, assets, review)
        print("published: %s" % moment_id)


if __name__ == "__main__":
    main()
