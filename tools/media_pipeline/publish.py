"""Upload approved assets to R2 and publish a Moments row to D1."""
import json
import os
import shutil
import subprocess
import uuid

from .config import D1_NAME, R2_BUCKET, ROOT
from .store import now_ms


def cloudflare_token():
    if os.environ.get("CLOUDFLARE_API_TOKEN"):
        return os.environ["CLOUDFLARE_API_TOKEN"]
    with open(os.path.join(ROOT, ".env")) as f:
        for line in f:
            if line.startswith("cloudflare_edit_workers_api_token="):
                return line.split("=", 1)[1].strip().strip('"')
    raise RuntimeError("CLOUDFLARE_API_TOKEN is not configured")


def wrangler_cmd():
    if os.environ.get("WRANGLER"):
        return [os.environ["WRANGLER"]]
    found = shutil.which("wrangler")
    if found:
        return [found]
    return ["npx", "wrangler"]


def _run(args, input_text=None):
    env = dict(os.environ)
    env["CLOUDFLARE_API_TOKEN"] = cloudflare_token()
    subprocess.run(wrangler_cmd() + args, check=True, env=env, cwd=ROOT,
                   input=input_text, text=input_text is not None)


def put_object(key, path, mime):
    _run(["r2", "object", "put", "%s/%s" % (R2_BUCKET, key),
          "--file", path, "--content-type", mime, "--remote"])


def put_text(key, text, mime="text/plain"):
    _run(["r2", "object", "put", "%s/%s" % (R2_BUCKET, key),
          "--pipe", "--content-type", mime, "--remote"], input_text=text)


def d1(sql):
    _run(["d1", "execute", D1_NAME, "--remote", "--command", sql])


def sql_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def publish_post(store, spec, plan, assets, review):
    unit = spec["unit"]
    entity_ids = []
    for scene in plan["scenes"]:
        for shot in scene["shots"]:
            for entity in shot["entities"]:
                store.ensure_entity(unit, entity["id"], entity["name"], entity["description"])
                if entity["id"] not in entity_ids:
                    entity_ids.append(entity["id"])
    for asset in assets:
        put_object("media/" + asset["id"], asset["path"], asset["mime"])
        put_text("media/" + asset["id"] + ".type", asset["mime"])
        asset["review"] = {"passed": review["passed"], "scores": review.get("scores") or {},
                           "verdict": review.get("verdict")}
        store.add_asset(asset)
    moment_id = "canon:%s:media:%s" % (unit, uuid.uuid4().hex)
    published_at = now_ms()
    image_ids = [a["id"] for a in assets]
    meta = json.dumps({"images": image_ids, "pipeline": "media-v1"}, ensure_ascii=False)
    d1("INSERT INTO moment_posts(id,scope,user,unit,kind,text,published_at,meta) "
       "VALUES(%s,'canon','',%s,'life',%s,%d,%s) "
       "ON CONFLICT(id) DO UPDATE SET text=excluded.text, "
       "published_at=excluded.published_at, meta=excluded.meta"
       % (sql_quote(moment_id), sql_quote(unit), sql_quote(plan["caption"]),
          published_at, sql_quote(meta)))
    store.record_post({"id": moment_id, "unit": unit, "caption": plan["caption"],
                       "mode": plan["mode"], "asset_ids": image_ids,
                       "entity_ids": entity_ids, "published_at": published_at,
                       "review": review.get("scores") or {},
                       "plan": plan})
    store.promote(entity_ids, image_ids)
    store.save()
    put_object("media/store.json", store.path, "application/json")
    return moment_id
