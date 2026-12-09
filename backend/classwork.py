"""Fiona's Class 进度：做过哪节、上次复盘想练什么。状态存 R2 {user}/class.json。

形如 {unit: {"at": ms, "focus": "..."}}：有 key 即做过，at 最大的是最近一节。
"""

import json


async def load(env, user: str):
    """返回 dict；读失败返回 None（调用方别拿它覆盖）。"""
    try:
        obj = await env.DATA.get(f"{user}/class.json")
        data = json.loads(await obj.text()) if obj is not None else {}
        if not isinstance(data, dict):
            return {}
        for rec in data.values():  # 旧记录没 n：上过即有 1 次
            if isinstance(rec, dict) and rec.get("at") and not rec.get("n"):
                rec["n"] = 1
        return data
    except Exception:
        return None


async def mark(env, user: str, unit: str, now: int, focus: str = "") -> dict:
    data = await load(env, user)
    if data is None:  # 读失败就别写，免得用一节覆盖掉历史
        return {}
    rec = data.get(unit) if isinstance(data.get(unit), dict) else {}
    rec["at"] = now
    rec["n"] = int(rec.get("n", 0)) + 1
    if focus:
        rec["focus"] = focus
    data[unit] = rec
    await env.DATA.put(f"{user}/class.json", json.dumps(data, ensure_ascii=False))
    return data


def last(data):
    """最近做过的一节及其记录；没有则 ("", {})。"""
    rows = [(u, r) for u, r in (data or {}).items() if isinstance(r, dict)]
    return max(rows, key=lambda kv: kv[1].get("at", 0), default=("", {}))
