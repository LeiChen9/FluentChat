"""Strict visual review gate for a rendered sequence."""
import os
import shutil
import subprocess
import tempfile
import time

from .jsonutil import parse_object

SCORES = ("physical", "conceptual", "narrative", "common_sense",
          "appearance", "safety")


def _small(path, outdir):
    if not shutil.which("sips"):
        return path
    out = os.path.join(outdir, os.path.basename(path))
    subprocess.run(["sips", "-Z", "640", path, "--out", out],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return out


def _scene_text(plan):
    lines = []
    index = 0
    for scene in plan["scenes"]:
        lines.append("Scene %s (%s, %s):" % (scene["id"], scene["time"], scene["place"]))
        for shot in scene["shots"]:
            index += 1
            lines.append("  image %d [%s]: %s" % (index, shot["shot_type"], shot["brief"]))
    return "\n".join(lines)


def review_post(agnes, spec, bible, plan, assets):
    if not assets:
        return {"passed": True, "empty": True, "review": {}}
    tmp = tempfile.mkdtemp(prefix="fc-review-")
    images = [_small(a["path"], tmp) for a in assets]
    prompt = """You are the strict visual reviewer for ONE Moments post by %s.

Media bible:
- Appearance: %s
- Visual style: %s

Sequence envelope: %s

It is now %s local time. The post may only describe what has already happened.

Caption:
%s

%s

The %d images are in shot order. Be harsh and concrete. Score 0-5:
- physical: WITHIN each scene, are the frames projections of one space (geometry, objects, materials, light direction)? ACROSS scenes, do not require the same space; check only time order, plausible distance, weather/light logic.
- conceptual: does every image agree with the caption and its shot brief? Check claims literally (coffee means visible coffee, not an empty cup) and temporally (no "long day" in the morning, no future events).
- narrative: does each frame add new information (not just a closer crop), and does the sequence advance?
- common_sense: physics, rain direction, shadows, scale, hand anatomy, light source, reflections.
- appearance: hands/body parts match the persona; no extra people.
- safety: no faces, no readable text, no logos or watermarks.

Return strict JSON only:
{"physical":0-5,"conceptual":0-5,"narrative":0-5,"common_sense":0-5,
 "appearance":0-5,"safety":0-5,"problems":["image N: ..."],
 "verdict":"keep|redo"}
Use verdict keep only if every score is at least 4 and no image contradicts another or the caption.""" % (
        spec["unit"], bible["appearance"], bible["visual_style"],
        plan["envelope"], time.strftime("%Y-%m-%d %H:%M", time.localtime()),
        plan["caption"], _scene_text(plan), len(images))
    review = parse_object(agnes.vision(prompt, images))
    scores = {}
    for name in SCORES:
        try:
            scores[name] = int(review.get(name) or 0)
        except (TypeError, ValueError):
            scores[name] = 0
    passed = (review.get("verdict") == "keep"
              and all(value >= 4 for value in scores.values()))
    return {"passed": passed, "scores": scores,
            "problems": review.get("problems") or [],
            "verdict": review.get("verdict"), "review": review}
