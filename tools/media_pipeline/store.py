"""Append-only media registry: entities, immutable assets and the post ledger."""
import json
import os
import time
import uuid


def now_ms():
    return int(time.time() * 1000)


def new_id(prefix):
    return "%s_%s_%s" % (prefix, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])


def empty_store():
    return {"version": 1, "entities": {}, "assets": {}, "posts": []}


class MediaStore:
    def __init__(self, path):
        self.path = path
        self.data = self._load()

    def _load(self):
        if not os.path.exists(self.path):
            return empty_store()
        with open(self.path) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("media store is not an object")
        for key, value in empty_store().items():
            data.setdefault(key, value)
        return data

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    def entity(self, entity_id):
        return self.data["entities"].get(entity_id)

    def entities_for(self, unit):
        return [e for e in self.data["entities"].values() if e.get("unit") == unit]

    def ensure_entity(self, unit, entity_id, name, description):
        entity = self.data["entities"].get(entity_id)
        if entity:
            return entity
        entity = {"id": entity_id, "unit": unit, "name": name,
                  "description": description, "status": "proposed",
                  "refs": [], "created_at": now_ms()}
        self.data["entities"][entity_id] = entity
        return entity

    def references(self, entity_ids):
        refs = []
        for entity_id in entity_ids:
            entity = self.data["entities"].get(entity_id)
            if entity and entity.get("status") == "canon":
                for asset_id in entity.get("refs") or []:
                    if asset_id not in refs:
                        refs.append(asset_id)
        return refs

    def asset(self, asset_id):
        return self.data["assets"].get(asset_id)

    def add_asset(self, asset):
        asset_id = asset["id"]
        if asset_id in self.data["assets"]:
            raise ValueError("asset id already exists: %s" % asset_id)
        self.data["assets"][asset_id] = asset

    def recent_posts(self, unit, limit=5):
        rows = [p for p in self.data["posts"] if p.get("unit") == unit]
        return rows[-limit:]

    def record_post(self, post):
        self.data["posts"].append(post)

    def promote(self, entity_ids, asset_ids):
        for entity_id in entity_ids:
            entity = self.data["entities"].get(entity_id)
            if not entity:
                continue
            entity["status"] = "canon"
            for asset_id in asset_ids:
                if asset_id not in entity["refs"]:
                    entity["refs"].append(asset_id)
