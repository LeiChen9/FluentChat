"""Render a validated sequence into 0-4 images."""
import os

from .api import download
from .store import new_id, now_ms


def resolve_references(store, shot, spec):
    refs = []
    for entity in shot["entities"]:
        for asset_id in store.references([entity["id"]]):
            asset = store.asset(asset_id) or {}
            ref = asset.get("path") or asset.get("url")
            if ref and ref not in refs:
                refs.append(ref)
    for ref in spec.get("references") or []:
        if ref not in refs:
            refs.append(ref)
    return refs


def image_prompt(spec, bible, scene, shot, index, total, refs):
    lines = [
        "A real phone photo from the life of %s." % spec["unit"],
        "Visual style: %s" % bible["visual_style"],
        "Appearance constraints: %s" % bible["appearance"],
        "Scene %s: %s, %s." % (scene["id"], scene["time"], scene["place"]),
        "Shot %d of %d: %s" % (index + 1, total, shot["brief"]),
    ]
    if shot.get("quiet_detail"):
        lines.append("Quiet detail somewhere in frame, unexplained: %s"
                     % shot["quiet_detail"])
    if refs:
        lines.append("Use the reference image(s) for identity, place, objects and light. "
                     "They are anchors, not compositions to copy.")
    lines.append("A physically plausible, ordinary moment. No faces. No readable text, "
                 "logos, brand marks or watermarks.")
    return "\n\n".join(lines)


def render_post(agnes, spec, bible, store, plan, outdir):
    os.makedirs(outdir, exist_ok=True)
    assets = []
    total = sum(len(scene["shots"]) for scene in plan["scenes"])
    index = 0
    for scene in plan["scenes"]:
        scene_ref = ""
        for shot in scene["shots"]:
            refs = resolve_references(store, shot, spec)
            if scene_ref and scene_ref not in refs:
                refs.insert(0, scene_ref)
            prompt = image_prompt(spec, bible, scene, shot, index, total, refs)
            url, b64 = agnes.image(prompt, references=refs,
                                   size=spec.get("size", "1K"),
                                   ratio=spec.get("ratio", "3:4"))
            if not url and not b64:
                raise RuntimeError("image model returned no image")
            path = os.path.abspath(os.path.join(outdir, "frame%d.png" % (index + 1)))
            source = url or ("data:image/png;base64," + b64)
            download(source, path)
            if not scene_ref:
                scene_ref = source
            assets.append({"id": new_id(spec["unit"].replace("persona-", "").lower()),
                           "unit": spec["unit"],
                           "entity_ids": [e["id"] for e in shot["entities"]],
                           "role": shot["shot_type"], "path": path, "url": url,
                           "mime": "image/png", "source": "agnes",
                           "model": agnes.image_model, "prompt": prompt,
                           "review": {}, "created_at": now_ms()})
            index += 1
    return assets
