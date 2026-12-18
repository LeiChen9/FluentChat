"""Sequence planning: one day/outing split into scenes and shots."""
import re
import time

from .bible import load_persona
from .jsonutil import parse_object

ENTITY_RE = re.compile(r"[a-z0-9][a-z0-9_/-]{2,79}")
SHOT_TYPES = ("wide", "medium", "detail")
BUCKET_RANK = {"morning": 0, "afternoon": 1, "evening": 2, "night": 3}


def _rank(text):
    low = str(text or "").lower()
    for name, rank in BUCKET_RANK.items():
        if name in low:
            return rank
    return None


def _allowed_ranks(now_ms):
    hour = time.localtime(now_ms / 1000).tm_hour
    if hour < 5:
        return {2, 3}
    if hour < 12:
        return {0}
    if hour < 18:
        return {0, 1}
    return {0, 1, 2, 3}


def _entity(raw, unit, store):
    if not isinstance(raw, dict):
        raise ValueError("entity must be an object")
    entity_id = str(raw.get("id") or "").strip().lower()
    entity_id = re.sub(r"[^a-z0-9_/-]+", "_", entity_id).strip("_")
    if not entity_id:
        raise ValueError("entity id is empty")
    if not entity_id.startswith(unit + "/"):
        entity_id = unit + "/" + entity_id.split("/")[-1]
    if not ENTITY_RE.fullmatch(entity_id):
        raise ValueError("bad entity id: %s" % entity_id)
    entity = {"id": entity_id, "name": str(raw.get("name") or "").strip()[:80],
              "description": str(raw.get("description") or "").strip()[:240]}
    known = store.entity(entity_id)
    if known:
        entity["name"] = known["name"]
        entity["description"] = known["description"]
    elif not entity["description"]:
        raise ValueError("new entity %s needs a description" % entity_id)
    return entity


def validate_sequence(plan, spec, store):
    unit = spec["unit"]
    max_frames = int(spec.get("max_frames") or 4)
    if plan.get("mode") != "sequence":
        raise ValueError("mode must be sequence")
    envelope = str(plan.get("envelope") or "").strip()
    if not envelope:
        raise ValueError("envelope is required")
    scenes = plan.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        raise ValueError("scenes must be a non-empty list")
    clean = []
    seen_scenes = set()
    seen_info = set()
    total = 0
    for index, scene in enumerate(scenes):
        if not isinstance(scene, dict):
            raise ValueError("scene %d is not an object" % (index + 1))
        scene_id = re.sub(r"[^a-z0-9_-]+", "-",
                          str(scene.get("id") or "scene-%d" % (index + 1)).lower()).strip("-")
        if not scene_id or scene_id in seen_scenes:
            raise ValueError("scene ids must be unique")
        seen_scenes.add(scene_id)
        shots = scene.get("shots")
        if not isinstance(shots, list) or not shots:
            raise ValueError("scene %s needs at least one shot" % scene_id)
        clean_shots = []
        for shot in shots:
            if not isinstance(shot, dict):
                raise ValueError("shot in %s is not an object" % scene_id)
            brief = str(shot.get("brief") or "").strip()
            new_info = str(shot.get("new_info") or "").strip()
            if not brief or not new_info:
                raise ValueError("every shot needs brief and new_info")
            if new_info.lower() in seen_info:
                raise ValueError("new_info is repeated: %s" % new_info[:60])
            seen_info.add(new_info.lower())
            shot_type = str(shot.get("shot_type") or "").strip().lower()
            if shot_type not in SHOT_TYPES:
                raise ValueError("bad shot_type in %s" % scene_id)
            entities = [_entity(e, unit, store) for e in (shot.get("entities") or [])]
            clean_shots.append({
                "brief": brief,
                "new_info": new_info,
                "shot_type": shot_type,
                "entities": entities,
                "quiet_detail": str(shot.get("quiet_detail") or "").strip()[:160],
            })
            total += 1
        if total > max_frames:
            raise ValueError("at most %d shots" % max_frames)
        clean.append({"id": scene_id,
                      "time": str(scene.get("time") or "").strip()[:80],
                      "place": str(scene.get("place") or "").strip()[:160],
                      "shots": clean_shots})
    if total < int(spec.get("min_frames") or 0):
        raise ValueError("this run needs at least %d shots" % int(spec["min_frames"]))
    now_ms = int(spec.get("now_ms") or time.time() * 1000)
    allowed = _allowed_ranks(now_ms)
    ranks = []
    for index, scene in enumerate(clean):
        rank = _rank(scene["time"])
        if rank is None:
            raise ValueError("scene %d time must name morning/afternoon/evening/night"
                             % (index + 1))
        if rank not in allowed:
            raise ValueError("scene %d time is in the future for now" % (index + 1))
        if ranks and rank < ranks[-1]:
            raise ValueError("scene times must be in order")
        ranks.append(rank)
    check = plan.get("self_check") or {}
    if check.get("padding") != "none" or check.get("plausible") != "ok":
        raise ValueError("self_check must report padding=none and plausible=ok")
    return {"mode": "sequence", "envelope": envelope,
            "summary": str(plan.get("summary") or "").strip()[:300],
            "scenes": clean, "self_check": check}


def sequence_prompt(spec, bible, store):
    unit = spec["unit"]
    known = store.entities_for(unit)
    return "\n\n".join([
        "You plan one Moments post for %s in FluentChat." % unit,
        "Persona voice:\n" + load_persona(unit),
        "Media bible:\nAppearance: %s\nVisual style: %s"
        % (bible["appearance"], bible["visual_style"]),
        "Current life state:\n%s" % (spec.get("state") or "(unspecified)"),
        "Current local time: %s. Scenes must already have happened."
        % time.strftime("%Y-%m-%d %H:%M", time.localtime()),
        "Soft shot target: %s (fewer is fine; never pad)"
        % (spec.get("frame_count") if spec.get("frame_count") is not None else "0-4"),
        ("Minimum shots for this run: %d." % int(spec["min_frames"])
         if spec.get("min_frames") is not None else ""),
        "Known entities:\n" + ("\n".join(
            "- %s | %s | %s" % (e["id"], e["name"], e["description"]) for e in known)
            if known else "(none yet)"),
        """Design rules:
- Build a Sequence: one person, one day or outing, a plausible travel range. Split it into 1-4 Scenes; each Scene is one continuous time and one physical space; each Scene has 1-3 Shots.
- Total shots 0-4. Fewer is better. Every shot must add information; a closer crop alone is not new information.
- Within one Scene, shots are projections of the same space: geometry, objects and light must agree. Across Scenes, places may differ if time order, distance and caption bridging make sense.
- The persona is never shown as a full person or face. Shots are POV, objects, hands or forearms only. Never write "the man sitting", "her face" or "she smiles".
- Hands may appear, but never near the face or mouth; never show lips, a face, or the persona drinking.
- Common sense is the baseline (rain outside, shadows, scale, hands). Never write impossible scenes.
- Appearance constraints always apply. No faces. No readable text, logos or watermarks in images.
- Entity ids must start with %s/. If a shot shows a known entity, include its id. New entities need a description.
Return strict JSON only:
{"mode":"sequence","envelope":"same person / day / plausible range",
 "summary":"...",
 "scenes":[{"id":"scene-slug","time":"morning","place":"the food truck counter",
 "shots":[{"brief":"...","new_info":"...","shot_type":"wide|medium|detail",
 "entities":[{"id":"%s/entity","name":"...","description":"..."}],
 "quiet_detail":""}]}],
 "self_check":{"padding":"none|present","plausible":"ok|bad"}}
Fill self_check honestly; revise before answering if padding is present or the day is not plausible.""" % (unit, unit),
    ])


def caption_prompt(spec, bible, plan):
    lines = ["You write the caption for one Moments post by %s." % spec["unit"],
             "Persona voice:\n" + load_persona(spec["unit"]),
             "Media bible style: %s" % bible["visual_style"],
             "Sequence envelope: %s" % plan["envelope"]]
    for scene in plan["scenes"]:
        lines.append("Scene %s (%s, %s):" % (scene["id"], scene["time"], scene["place"]))
        for shot in scene["shots"]:
            lines.append("- [%s] %s (adds: %s)" % (shot["shot_type"], shot["brief"],
                                                   shot["new_info"]))
    lines.append("""Rules:
- The persona's voice: short, natural, no hashtags, never mention learning English.
- Feelings are allowed. Do NOT introduce visual elements, objects, places, actions or people absent from the shots.
- If the post spans several scenes, name the bridge explicitly (for example "morning X. now Y").
- If a hidden detail exists, do not explain it.
Return strict JSON only: {"caption":"..."}""")
    return "\n\n".join(lines)


def generate_plan(agnes, spec, bible, store):
    prompt = sequence_prompt(spec, bible, store)
    last = None
    plan = None
    for _ in range(2):
        try:
            plan = validate_sequence(parse_object(agnes.text(prompt, temperature=0.8)),
                                     spec, store)
            break
        except Exception as e:
            last = e
            prompt += ("\n\nYour previous answer was rejected: %s. "
                       "Return corrected JSON only." % str(e)[:200])
    if plan is None:
        raise RuntimeError("planning failed: %s" % last)
    raw = agnes.text(caption_prompt(spec, bible, plan), temperature=0.85)
    caption = str(parse_object(raw).get("caption") or "").strip()
    if not caption or len(caption) > 500:
        raise RuntimeError("caption must be 1-500 characters")
    plan["caption"] = caption
    return plan
