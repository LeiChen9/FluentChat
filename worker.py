"""FluentChat backend: Gemini Live tokens, persona text chat, Web Push.

The message chain lives in D1 (backend/convo.py). A send only stores the user
message and schedules a reply; the server-side scheduler generates when the
persona is actually available. Offline personas do nothing: no read, no model
call, no push. The phone is a renderer, not a timing source."""

import base64
import json
import random
import re
from urllib.parse import unquote, urlsplit

from workers import Response, WorkerEntrypoint, fetch as js_fetch
from workers import wait_until
from workers.asgi import run_in_background
from backend import auth, classwork, cloud_npc, convo, learner, life, moments, relationship
from backend.common import (ENDPOINTS, _load_subs, _save_subs, ai_transcribe,
                            bind_worker_env, env_key,
                            groq_transcribe, run_chain, vapid_pubkey)
from backend.prompt_data import PROMPTS
from backend.time_context import DEFAULT_TZ_OFFSET, build_time_context, clamp_tz
from backend.units import CLASS_INTRO, UNIT_LESSONS
from backend.config import (AUTH_TOKENS_URL, HEAVY_USERS_PER_TICK,
                            HIST_MAX_CHARS, HIST_MAX_ITEMS, MODEL, NAMES,
                            PERSONAS, SPLIT_CAPS, UNITS, VOICE, VOICE_BY_ID)
from backend.sticker_data import STICKERS, STICKER_IDS


def to_messages(unit: str, history: list[dict], tz_offset: int = DEFAULT_TZ_OFFSET,
                life_state: dict | None = None,
                contact: dict | None = None, canon: str = "",
                learner_state: dict | None = None,
                rel_stage: str = "", stickers: list | None = None) -> list[dict]:
    """NPC only: persona prompt + life + time sense; history as user/assistant."""
    ctx = build_time_context(history, tz_offset)
    sys_text = (_persona_system(unit, tz_offset, ctx['header'], life_state, contact,
                               canon, learner_state, rel_stage)
                + "\n\n" + read_prompt('chat_json'))
    if stickers:
        lines = "\n".join(f"- {s['id']}: {s['text']} ({s['mood']})" for s in stickers)
        sys_text += ("\n\n# Stickers you can send\n"
                     "Use a sticker rarely, only when it truly fits. If you use one, "
                     "put its id in the optional top-level \"sticker\" field.\n" + lines)
    msgs = [{"role": "system", "content": sys_text}]
    if not history:
        msgs.append({"role": "user", "content": "(Wait for the user to start.)"})
        return msgs
    for h, dated in zip(history, ctx["history"]):
        prefix = f"{dated['prefix']} " if dated["prefix"] else ""
        msgs.append({"role": "user" if h["who"] == "me" else "assistant",
                     "content": prefix + h["text"]})
    return msgs


def read_prompt(name: str) -> str:
    return PROMPTS[name.removesuffix(".md")]


REL_LINES = {
    "familiar": "You two have talked a few times now. You can be a little more relaxed and pick up something from before when it fits.",
    "close": "You two are close now. Joke, tease gently, and bring up shared history naturally.",
    "old_friend": "You two are old friends. Keep it easy and casual, with inside references when they land.",
}


def _persona_system(unit: str, tz_offset: int, header: str,
                    life_state: dict | None, contact: dict | None,
                    canon: str = "", learner_state: dict | None = None,
                    rel_stage: str = "") -> str:
    blocks = [read_prompt('text_style'), read_prompt(unit)]
    if life_state is not None:
        blocks.append(life.render(life_state, contact or {},
                                  cloud_npc.now_ms(), tz_offset))
    if canon:
        blocks.append(canon)
    if learner_state is not None:
        blocks.append(learner.render(learner_state))
    if REL_LINES.get(rel_stage):
        blocks.append(REL_LINES[rel_stage])
    blocks.append(header)
    return "\n\n".join(blocks)


async def _relation(env, user: str, unit: str, tz: int) -> str:
    row = await env.DB.prepare(
        "SELECT SUM(CASE WHEN kind='text' THEN 1 ELSE 0 END) AS texts, "
        "SUM(CASE WHEN kind='call' THEN 1 ELSE 0 END) AS calls, "
        "COUNT(DISTINCT date(t / 1000 - ?, 'unixepoch')) AS days "
        "FROM messages WHERE user=? AND unit=?").bind(tz * 60, user, unit).first()
    texts = int(row["texts"] or 0) if row else 0
    calls = int(row["calls"] or 0) if row else 0
    days = int(row["days"] or 0) if row else 0
    return relationship.derive(texts=texts, calls=calls, days=days,
                               events=("call",) if calls else ())["stage"]


SENT_RE = re.compile(r"(?<=[.!?…])\s+")


def reply_bucket(energy) -> str:
    e = energy if isinstance(energy, (int, float)) and not isinstance(energy, bool) else 0.5
    if e < 0.4:
        return "short"
    if e < 0.7:
        return "medium"
    return "long"


def parse_chat(raw: str) -> dict:
    """Take reply/energy/thread from JSON; otherwise treat the raw text as reply."""
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[A-Za-z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
    except Exception:
        m = re.search(r"\{.*\}", s, re.S)
        try:
            obj = json.loads(m.group(0)) if m else {}
        except Exception:
            obj = {}
    reply = obj.get("reply") if isinstance(obj, dict) else None
    sticker = str(obj.get("sticker") or "").strip()[:40] if isinstance(obj, dict) else ""
    if not isinstance(reply, str) or not reply.strip():
        reply = "" if s.startswith("{") else raw.strip()
        return {"reply": reply, "energy": None, "thread": "", "sticker": sticker}
    energy = obj.get("energy")
    if not isinstance(energy, (int, float)) or isinstance(energy, bool):
        energy = None
    else:
        energy = max(0.0, min(1.0, float(energy)))
    return {"reply": reply.strip(), "energy": energy,
            "thread": str(obj.get("thread") or "").strip(), "sticker": sticker}


def split_reply(unit: str, raw: str) -> list[str]:
    p = parse_chat(raw)
    if not p["reply"]:
        return []
    cap = SPLIT_CAPS.get(unit, {}).get(reply_bucket(p["energy"]), 2)
    parts = []
    for line in re.split(r"\n+", p["reply"]):
        heap = []
        for sentence in (x.strip() for x in SENT_RE.split(line.strip()) if x.strip()):
            heap.append(sentence)
            if len(heap) >= cap:
                parts.append(" ".join(heap))
                heap = []
        if heap:
            parts.append(" ".join(heap))
    if len(parts) > 3:
        parts = parts[:2] + [" ".join(parts[2:])]
    return parts


PRO_REQ = (
    "(Proactive turn. Nobody spoke just now: text me first like a friend would. "
    "Pick up whatever we talked about recently or something happening in your day "
    "right now. Approach it from a different angle than your previous proactive "
    "texts: share a slice of your day, wonder what I'm up to, or revisit an old "
    "topic with something new. Let the time since we last talked shape how you "
    "open. Keep it a quick text: usually a few words or one short sentence, two "
    "short sentences at most; a polished paragraph is not how friends text. "
    "Not a meta-greeting, don't mention that you haven't heard from me.)"
)
PRO_REQ_LOW = (
    "(Quiet reach-out. I didn't answer your last text, so do not ask for a reply, "
    "do not mention the silence, and do not explain why you're texting. Share one "
    "small true thing from your day or a memory of us that just surfaced, in one "
    "short line. Let it stand on its own: no question, no 'you there', no guilt. "
    "One text bubble only.)"
)
BURST_REQ = (
    "(Follow-up turn: you just texted and, like a real friend, you want to add one "
    "quick thing. 1-2 short casual lines. Don't start a big new topic.)"
)
WELCOME_REQ = (
    "(First message ever: this person just joined and hasn't said anything yet. "
    "It's {part} for them right now. You text first, like a friend who just added "
    "them: one or two very short, simple sentences (A1, common words, lowercase, "
    "casual), a little of your own day that fits the time, and at most one easy "
    "thing to answer. Don't ask their name or where they live, and don't mention "
    "the app, learning English, or being told to say hi.)"
)
WELCOME_FALLBACK = "hey, i'm {name}. what are you doing right now?"


def _part_of_day(ms: int, tz_offset: int) -> str:
    h = ((ms // 60000 - tz_offset) // 60) % 24
    if h < 5 or h >= 23:
        return "late night"
    return ("morning" if h < 11 else "midday" if h < 14
            else "afternoon" if h < 18 else "evening")


async def _auth_route(fn, request) -> Response:
    try:
        body = await request.json()
    except Exception:
        body = {}
    auth._secure_cookie = str(getattr(request, "url", "")).startswith("https://")
    try:
        return await fn(body)
    except auth.Bad as e:
        return Response.json({"error": e.detail}, status=e.status)


def sanitize_history(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        who, text = item.get("who"), item.get("text")
        if who not in ("me", "ai") or not isinstance(text, str):
            continue
        text = text.strip()
        if not text:
            continue
        entry = {"who": who, "text": text[:HIST_MAX_CHARS]}
        ts = item.get("t")
        if isinstance(ts, (int, float)) and ts > 0:
            entry["t"] = int(ts)
        out.append(entry)
    return out[-HIST_MAX_ITEMS:]


def _rows_to_hist(rows: list) -> list[dict]:
    out = []
    for r in rows:
        text = (f"[sent a sticker: {r['text']}]"
                if r["kind"] == "sticker" else r["text"])
        out.append({"who": r["role"], "text": text, "t": r["t"]})
    return out


def clean_call_turns(raw) -> list[dict]:
    out: list[dict] = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict):
            continue
        who, text = item.get("who"), item.get("text")
        if who not in ("me", "ai") or not isinstance(text, str):
            continue
        text = text.strip()[:500]
        if not text:
            continue
        out.append({"who": who, "text": text})
        if len(out) >= 60:
            break
    return out


def _review_json(text: str) -> dict:
    t = (text or "").strip()
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("模型没给出 JSON")
    return json.loads(t[a:b + 1], strict=False)


def clean_review(data) -> dict:
    if not isinstance(data, dict):
        raise ValueError("点评不是对象")

    def s(x, limit):
        return str(x).strip()[:limit] if isinstance(x, (str, int, float)) else ""

    def ls(x, limit=3, size=200):
        if not isinstance(x, list):
            return []
        return [s(i, size) for i in x if s(i, size)][:limit]

    lines = []
    for it in data.get("lines") or []:
        if not isinstance(it, dict):
            continue
        i, better, note = it.get("i"), s(it.get("better"), 300), s(it.get("note"), 200)
        if isinstance(i, int) and better:
            lines.append({"i": i, "better": better, "note": note})
    return {
        "overall": s(data.get("overall"), 500),
        "good": ls(data.get("good")),
        "improve": ls(data.get("improve")),
        "focus": ls(data.get("focus")),
        "carry": s(data.get("carry"), 200),
        "lines": lines[:60],
    }


def call_review_messages(turns: list[dict], prior: str = "") -> list[dict]:
    lines = [
        f"[{i}] {'用户' if t['who'] == 'me' else 'NPC'}：{t['text']}"
        for i, t in enumerate(turns)
    ]
    body = "# 通话转写\n" + "\n".join(lines)
    if prior:
        body += ("\n\n# 上次的练习重点\n" + prior +
                 "\n把这次有没有体现这一点写进 carry；没体现也如实说，别硬提。")
    return [
        {"role": "system", "content": read_prompt("call_review")},
        {"role": "user", "content": body},
    ]


def build_system_instruction(
    unit: str, history: list[dict] | None = None,
    tz_offset: int = DEFAULT_TZ_OFFSET,
    life_state: dict | None = None, contact: dict | None = None,
    practice: bool = False, canon: str = "",
    learner_state: dict | None = None,
    class_note: str = "",
    rel_stage: str = "",
) -> str:
    history = history or []
    base_name = "base-ch2.md" if unit in ("unit-07", "unit-08", "unit-09", "unit-10", "unit-11", "unit-12") else "base.md"
    if unit in PERSONAS:
        ctx = build_time_context(history, tz_offset)
        text = _persona_system(unit, tz_offset, ctx['header'], life_state, contact,
                               canon, learner_state, rel_stage)
        dated = ctx["history"]
    else:
        parts = [read_prompt(base_name)]
        if practice:
            parts.append(read_prompt("fiona_class"))
        parts.append(read_prompt(f"{unit}.md"))
        if practice and class_note:
            parts.append("# 上次课堂\n" + class_note)
        text = "\n\n".join(parts)
        dated = [{"who": h["who"], "text": h["text"], "prefix": ""} for h in history]
    if not history:
        return text
    speaker = {"me": "用户", "ai": "你"}
    lines = "\n".join(
        f"{d['prefix'] + ' ' if d['prefix'] else ''}{speaker[d['who']]}：{d['text']}"
        for d in dated
    )
    if unit in PERSONAS:
        return (
            f"{text}\n\n"
            "# 此前的对话记录\n"
            "这是你和该用户之前的聊天与通话记录（含语音通话的转写），"
            "按时间从早到晚，日期变化时标出：\n"
            f"{lines}"
        )
    return (
        f"{text}\n\n"
        "# 此前的对话记录\n"
        "这是你和该用户之前的聊天与通话记录（含语音通话的转写），"
        "按时间从早到晚：\n"
        f"{lines}\n\n"
        "用户这次回来是接着聊。收到唤醒输入后不要重说开场白、"
        "不要重新自我介绍，也不要再念【本次话题】里的开场白 —— "
        "用一两句自然接上上次聊到哪儿（或接着上次的问题），然后继续。"
    )


def build_token_payload(
    unit: str, history: list[dict] | None = None,
    tz_offset: int = DEFAULT_TZ_OFFSET,
    life_state: dict | None = None, contact: dict | None = None,
    practice: bool = False, voice: str | None = None, canon: str = "",
    learner_state: dict | None = None,
    class_note: str = "",
    rel_stage: str = "",
) -> dict:
    return {
        "uses": 1,
        "bidiGenerateContentSetup": {
            "model": f"models/{MODEL}",
            "systemInstruction": {
                "parts": [
                    {"text": build_system_instruction(unit, history, tz_offset,
                                                      life_state, contact, practice,
                                                      canon, learner_state,
                                                      class_note, rel_stage)}
                ]
            },
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": voice or VOICE_BY_ID.get(unit, VOICE)
                        }
                    }
                },
            },
            "outputAudioTranscription": {},
            "inputAudioTranscription": {},
        },
    }


_CONTACTS: dict[str, dict] = {}


async def _contact(env, unit: str) -> dict | None:
    cached = _CONTACTS.get(unit)
    if cached is not None:
        return cached
    try:
        res = await env.ASSETS.fetch(
            f"https://assets.local/assets/contacts/{unit.removeprefix('persona-')}/contact.json")
        if not res.ok:
            return None
        val = await res.json()
    except Exception:
        return None
    _CONTACTS[unit] = val
    return val


def _voice_ext(mime: str) -> str:
    if "mp4" in mime or "m4a" in mime or "aac" in mime: return "m4a"
    if "ogg" in mime: return "ogg"
    if "wav" in mime: return "wav"
    if "mpeg" in mime or "mp3" in mime: return "mp3"
    return "webm"


VOICE_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
MEDIA_ID_RE = re.compile(r"[A-Za-z0-9_-]{4,64}")


async def _prepare_reply(env, user: str, unit: str, now: int, tz: int):
    """Status + wake + due + warm for a freshly stored user message."""
    contact = await _contact(env, unit) or {}
    conv = await convo.load(env, user, unit, now)
    st = convo.status(contact, conv, user, unit, now, tz)
    warm = now - await convo.last_ai_t(env, user, unit) < 90_000
    if st == "offline":
        wake = convo.wake_at(contact, now, tz)
        due = wake + (convo.reply_delay(contact, "active", warm) or 5000)
    else:
        wake = 0
        due = now + (convo.reply_delay(contact, st, warm) or 5000)
    return st, wake, due, warm


async def _store_user_message(env, user: str, unit: str, text: str, now: int,
                              tz: int, *, kind: str = "text",
                              client_id: str | None = None, dur: int = 0,
                              log: str = "", arm_reply: bool = True):
    """Store a user turn and (optionally) arm the reply job; returns (mid, st, wake, due)."""
    if arm_reply:
        st, wake, due, warm = await _prepare_reply(env, user, unit, now, tz)
    else:
        st, wake, due, warm = "active", 0, 0, False
    mid, created = await convo.append(env, user, unit, "me", text, now,
                                      kind=kind, client_id=client_id, dur=dur)
    if created and arm_reply:
        await convo.enqueue(env, user, unit, "reply", due,
                            f"reply:{user}:{unit}:{mid}", {"msg_id": mid}, now)
        await convo.ensure_job(env, user, "", "level_tick",
                               f"ltick:{user}", now, now)
        await convo.bump_engagement(env, user, unit, now, warm)
        tag = "voice" if kind == "voice" else "msg"
        print(f"[{tag}] {user}/{unit} id={mid} status={st} due={due}"
              + (f" {log}" if log else ""))
    elif created:
        tag = "voice" if kind == "voice" else "msg"
        print(f"[{tag}] {user}/{unit} id={mid} (no reply) {log}".strip())
    else:
        nxt = await convo.pending_due(env, user, unit)
        due = int(nxt["due_at"]) if nxt else 0
    return mid, st, wake, due


async def _load_users(env) -> dict:
    try:
        obj = await env.DATA.get("users.json")
        users = json.loads(await obj.text()) if obj is not None else {}
    except Exception as e:
        print(f"[cron] users.json read failed: {type(e).__name__}: {e}")
        users = {}
    return users if isinstance(users, dict) else {}


async def _simplify_reply(reply: str, allow) -> str:
    """把一句超纲的话用小学词表重写；失败返回空，调用方保留原句。"""
    system = (read_prompt("simplify") + "\n\nAllowed words:\n"
              + " ".join(sorted(allow)))
    try:
        out = await run_chain([{"role": "system", "content": system},
                               {"role": "user", "content": reply}])
        return (out.get("content") or "").strip()
    except Exception as e:
        print(f"[simplify] failed: {type(e).__name__}: {str(e)[:120]}")
        return ""




class Default(WorkerEntrypoint):
    async def fetch(self, request):
        bind_worker_env(self.env)
        auth.bind_r2(self.env)
        path = str(request.url).split("?", 1)[0]
        route = urlsplit(str(request.url)).path  # 相对路径：前缀/分段匹配用它，别用绝对 URL
        query = dict(pair.split("=", 1) for pair in urlsplit(str(request.url)).query.split("&") if "=" in pair)

        if request.method == "POST" and path.endswith("/register"):
            return await _auth_route(auth.register, request)
        if request.method == "POST" and path.endswith("/login"):
            return await _auth_route(auth.login, request)
        if request.method == "POST" and path.endswith("/recover"):
            return await _auth_route(auth.recover, request)
        if request.method == "POST" and path.endswith("/reset"):
            return await _auth_route(auth.reset, request)
        if request.method == "POST" and path.endswith("/logout"):
            return await _auth_route(lambda body: auth.logout(), request)
        if request.method == "GET" and path.endswith("/me"):
            return auth.me(await auth.resolve_user(request))

        user = await auth.resolve_user(request)

        if request.method == "GET" and path.endswith("/health"):
            has = sum(bool(env_key(ep["env"])) for ep in ENDPOINTS.values())
            try:
                h = await convo.health(self.env)
            except Exception:
                h = {}
            age = (convo.now_ms() - int(h.get("last_drain_at") or 0)) if h else None
            return Response.json({
                "ok": True,
                "model": MODEL,
                "voice": VOICE,
                "has_key": env_key("GEMINI_API_KEY") is not None,
                "chain_ready": has,
                "drain_age_ms": age,
                "jobs": {"pending": int(h.get("pending") or 0) if h else 0,
                         "leased": int(h.get("leased") or 0) if h else 0,
                         "dead": int(h.get("dead") or 0) if h else 0},
            })

        if request.method == "GET" and path.endswith("/stickers"):
            return Response.json({"stickers": STICKERS})

        if request.method == "GET" and path.endswith("/practice/plan"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            done = await classwork.load(self.env, user) or {}
            last_unit, _ = classwork.last(done)
            return Response.json({
                "intro": CLASS_INTRO,
                "last": {"unit": last_unit,
                         "title": UNIT_LESSONS.get(last_unit, {}).get("title", "")},
                "units": [
                    {
                        "id": uid,
                        "chapter": lesson["chapter"],
                        "title": lesson["title"],
                        "can_do": lesson["can_do"],
                        "n": int((done.get(uid) or {}).get("n", 0)),
                        "lesson": {
                            key: lesson[key]
                            for key in ("scene", "outcomes", "questions",
                                        "phrases", "challenge", "prep")
                        },
                    }
                    for uid, lesson in UNIT_LESSONS.items()
                ]
            })

        if request.method == "GET" and path.endswith("/moments"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            try:
                before = int(query.get("before") or 0)
            except ValueError:
                before = 0
            try:
                limit = int(query.get("limit") or moments.DEFAULT_LIMIT)
            except ValueError:
                limit = moments.DEFAULT_LIMIT
            avatar = ""
            try:
                obj = await self.env.DATA.get(f"{user}/avatar.txt")
                avatar = (await obj.text()) if obj is not None else ""
            except Exception:
                avatar = ""
            return Response.json({
                "viewer": {"name": user, "avatar": avatar},
                "moments": await moments.feed(self.env, user, before, limit),
            })

        if not user and request.method != "GET":
            return Response.json({"error": "请先登录"}, status=401)

        if request.method == "POST" and path.endswith("/moments"):
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            post = await moments.create_post(self.env, user, body.get("text"))
            if post is None:
                return Response.json({"error": "动态不能为空"}, status=400)
            now = convo.now_ms()
            for unit in sorted(PERSONAS):
                await convo.enqueue(
                    self.env, user, unit, "moment_react",
                    now + moments.reaction_delay_ms(unit),
                    f"mreact:{post['id']}:{unit}", {"moment_id": post["id"]}, now)
            return Response.json({"moment": post})

        if request.method == "POST" and route.startswith("/moments/"):
            parts = [p for p in route.split("/") if p]
            moment_id = unquote(parts[-2]) if len(parts) >= 2 else ""
            action = parts[-1] if parts else ""
            if not moment_id:
                return Response.json({"error": "moment id 缺失"}, status=400)
            if action == "like":
                liked = await moments.toggle_like(self.env, user, moment_id)
                if liked is None:
                    return Response.json({"error": "动态不存在"}, status=404)
                return Response.json({"liked": liked})
            if action == "comment":
                try:
                    body = await request.json()
                except Exception:
                    return Response.json({"error": "请求体不是合法 JSON"}, status=400)
                parent = body.get("parent_id")
                try:
                    parent_id = int(parent) if parent is not None else None
                except (TypeError, ValueError):
                    parent_id = None
                comment = await moments.add_comment(
                    self.env, user, moment_id, body.get("text"), parent_id)
                if comment is None:
                    return Response.json({"error": "评论不能为空"}, status=400)
                post = await moments.visible_post(self.env, moment_id, user)
                unit = post["unit"] if post else None
                if unit not in PERSONAS and parent_id:
                    parent_row = await self.env.DB.prepare(
                        "SELECT actor FROM moment_reactions WHERE id=? AND moment_id=? AND user=?"
                    ).bind(parent_id, moment_id, user).first()
                    actor = parent_row["actor"] if parent_row else None
                    if actor in PERSONAS:
                        unit = actor
                if unit in PERSONAS:
                    now = convo.now_ms()
                    await convo.enqueue(
                        self.env, user, unit, "moment_reply",
                        now + moments.reaction_delay_ms(unit),
                        f"mreply:{comment['id']}", {
                            "moment_id": moment_id,
                            "parent_id": comment["id"],
                            "text": comment["text"],
                        }, now)
                return Response.json({"comment": comment})
            return Response.json({"error": "未知的 moment 操作"}, status=404)

        # ── message chain ────────────────────────────────────────────────
        if request.method == "POST" and path.endswith("/messages"):
            body = await request.json()
            unit = body.get("unit")
            text = str(body.get("text") or "").strip()[:2000]
            sticker = str(body.get("sticker") or "").strip()
            if unit not in PERSONAS:
                return Response.json({"error": f"unit 只收 {sorted(PERSONAS)}"}, status=400)
            if sticker:
                if sticker not in STICKER_IDS:
                    return Response.json({"error": "表情不存在"}, status=400)
                text = sticker
            if not text:
                return Response.json({"error": "消息不能为空"}, status=400)
            client_id = str(body.get("client_id") or "")[:64] or None
            now = convo.now_ms()
            tz = clamp_tz(body.get("tz"))
            await convo.set_tz(self.env, user, tz)
            mid, st, wake, due = await _store_user_message(
                self.env, user, unit, text, now, tz,
                kind="sticker" if sticker else "text", client_id=client_id)
            return Response.json({"id": mid, "t": now, "status": st,
                                  "wake_at": wake, "reply_due_at": due})

        if request.method == "POST" and path.endswith("/voice"):
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            unit = body.get("unit")
            if unit not in PERSONAS:
                return Response.json({"error": f"unit 只收 {sorted(PERSONAS)}"}, status=400)
            client_id = str(body.get("client_id") or "")
            if not VOICE_ID_RE.fullmatch(client_id):
                return Response.json({"error": "client_id 非法"}, status=400)
            data = str(body.get("data") or "")
            try:
                audio = base64.b64decode(data.split(",", 1)[1])
            except Exception:
                return Response.json({"error": "音频格式不对"}, status=400)
            if not audio or len(audio) > 3_000_000:
                return Response.json({"error": "音频为空或超过 3MB"}, status=400)
            mime = str(body.get("mime") or "audio/webm").split(";")[0].strip()[:40]
            if not mime.startswith("audio/"):
                mime = "audio/webm"
            dur = max(0, min(60_000, int(body.get("dur") or 0)))
            now = convo.now_ms()
            tz = clamp_tz(body.get("tz"))
            await convo.set_tz(self.env, user, tz)
            await self.env.DATA.put(f"{user}/voice/{client_id}", audio)
            await self.env.DATA.put(f"{user}/voice/{client_id}.type", mime)
            transcript, stt = await ai_transcribe(self.env, audio)
            trace = [f"ai={stt}"]
            if not transcript:
                gtext, gstt = await groq_transcribe(audio, f"voice.{_voice_ext(mime)}", mime)
                trace.append(f"groq={gstt}")
                if gtext:
                    transcript = gtext
            text = transcript or ""
            mid, st, wake, due = await _store_user_message(
                self.env, user, unit, text, now, tz, kind="voice",
                client_id=client_id, dur=dur, log=" ".join(trace),
                arm_reply=bool(text))
            return Response.json({"id": mid, "t": now, "status": st,
                                  "wake_at": wake, "reply_due_at": due})

        if request.method == "GET" and path.endswith("/conversation"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            unit = query.get("unit")
            if unit not in PERSONAS:
                return Response.json({"error": "unit 非法"}, status=400)
            after = int(query.get("after") or 0)
            before = int(query.get("before") or 0)
            limit = min(100, max(1, int(query.get("limit") or 50)))
            contact = await _contact(self.env, unit) or {}
            await self._kick_due(self.env, user, unit)
            now = convo.now_ms()
            tz = int((await convo.prefs(self.env, user))["tz_offset"])
            conv = await convo.load(self.env, user, unit, now)
            st = convo.status(contact, conv, user, unit, now, tz)
            rows = await convo.tail(self.env, user, unit, after, limit, before)
            # 任何人第一次打开的空会话，都由这位朋友先开口，而不是留个空壳等用户打字。
            if not rows and after == 0 and before == 0:
                await convo.ensure_job(self.env, user, unit, "welcome",
                                       f"welcome:{user}:{unit}", now, now)
                await self._kick_due(self.env, user, unit)
            cursor = int(rows[-1]["id"]) if rows else after
            typing = bool(conv["turn_id"] and int(conv["turn_expires_at"] or 0) > now)
            nxt = await convo.pending_due(self.env, user, unit)
            return Response.json({
                "unit": unit,
                "status": st,
                "typing": typing,
                "wake_at": convo.wake_at(contact, now, tz) if st == "offline" else 0,
                "reply_due_at": int(nxt["due_at"]) if nxt else None,
                "cursor": cursor,
                "seen": int(conv["user_seen_seq"] or 0),
                "messages": rows,
            })

        if request.method == "GET" and path.endswith("/voice"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            unit = query.get("unit")
            client_id = query.get("client_id") or ""
            if unit not in PERSONAS or not VOICE_ID_RE.fullmatch(client_id):
                return Response.json({"error": "参数非法"}, status=400)
            try:
                t_obj = await self.env.DATA.get(f"{user}/voice/{client_id}.type")
                mime = (await t_obj.text()).strip() if t_obj is not None else ""
                obj = await self.env.DATA.get(f"{user}/voice/{client_id}")
                if obj is None:
                    return Response.json({"error": "语音不存在"}, status=404)
                return Response(obj.body, headers={
                    "Content-Type": mime or "application/octet-stream",
                    "Cache-Control": "private, max-age=86400"})
            except Exception as e:
                print(f"[voice] read failed: {type(e).__name__}: {str(e)[:120]}")
                return Response.json({"error": "语音读取失败"}, status=502)

        if request.method == "GET" and route.startswith("/media/"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            media_id = route[len("/media/"):]
            if not MEDIA_ID_RE.fullmatch(media_id):
                return Response.json({"error": "媒体不存在"}, status=404)
            try:
                obj = await self.env.DATA.get(f"media/{media_id}")
                if obj is None:
                    return Response.json({"error": "媒体不存在"}, status=404)
                t_obj = await self.env.DATA.get(f"media/{media_id}.type")
                mime = (await t_obj.text()).strip() if t_obj is not None else "image/jpeg"
                return Response(obj.body, headers={
                    "Content-Type": mime,
                    "Cache-Control": "private, max-age=86400"})
            except Exception as e:
                print(f"[media] read failed: {type(e).__name__}: {str(e)[:120]}")
                return Response.json({"error": "媒体读取失败"}, status=502)

        if request.method == "GET" and path.endswith("/conversations"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            now = convo.now_ms()
            tz = int((await convo.prefs(self.env, user))["tz_offset"])
            if not await convo.has_messages(self.env, user):
                await convo.ensure_job(self.env, user, "persona-leo", "welcome",
                                       f"welcome:{user}:persona-leo", now, now)
                await self._kick_due(self.env, user, "persona-leo")
            units = sorted(PERSONAS)
            convs = await convo.load_all(self.env, user, units, now)
            unread = await convo.unread_many(self.env, user, units)
            last = await convo.last_any_many(self.env, user, units)
            out = []
            for unit in units:
                contact = await _contact(self.env, unit) or {}
                conv = convs.get(unit) or await convo.load(self.env, user, unit, now)
                st = convo.status(contact, conv, user, unit, now, tz)
                out.append({
                    "unit": unit,
                    "status": st,
                    "wake_at": convo.wake_at(contact, now, tz) if st == "offline" else 0,
                    "unread": unread.get(unit, 0),
                    "last": last.get(unit),
                    "typing": bool(conv["turn_id"] and int(conv["turn_expires_at"] or 0) > now),
                })
            return Response.json({"conversations": out})

        if request.method == "POST" and path.endswith("/seen"):
            body = await request.json()
            unit = body.get("unit")
            seq = body.get("seq")
            if unit not in PERSONAS or not isinstance(seq, (int, float)):
                return Response.json({"error": "unit/seq 非法"}, status=400)
            await convo.set_seen(self.env, user, unit, int(seq), convo.now_ms())
            return Response.json({"ok": True})

        if request.method == "POST" and path.endswith("/transcript"):
            body = await request.json()
            unit = body.get("unit")
            turns = clean_call_turns(body.get("turns"))
            call = body.get("call") or {}
            practice = bool(body.get("practice"))
            if unit not in PERSONAS:
                return Response.json({"error": "unit 非法"}, status=400)
            now = convo.now_ms()
            cid = str(call.get("id") or "")
            dur = int(call.get("dur") or 0)
            for i, t in enumerate(turns):
                await convo.append(self.env, user, unit, t["who"], t["text"], now + i,
                                   kind="transcript", hidden=1,
                                   client_id=f"{cid}:t{i}" if cid else None)
            if cid and call.get("text"):
                await convo.append(self.env, user, unit, "me", str(call["text"])[:120],
                                   now, kind="call", client_id=cid, dur=dur,
                                   hidden=1 if practice else 0)
            await moments.schedule_echo(self.env, user, unit, now)
            return Response.json({"ok": True})

        if request.method == "GET" and path.endswith("/calls"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            res = await self.env.DB.prepare(
                "SELECT c.unit unit, c.text text, c.dur dur, c.t t, c.client_id cid, "
                "r.text review FROM messages c LEFT JOIN messages r "
                "ON r.user=c.user AND r.kind='review' AND r.client_id='rev:'||c.client_id "
                "WHERE c.user=? AND c.kind='call' ORDER BY c.id DESC LIMIT 50"
            ).bind(user).all()
            out = []
            for r in res.results:
                cid = r["cid"] or ""
                try:
                    review = json.loads(r["review"]) if r["review"] else None
                except Exception:
                    review = None
                unit = r["unit"]
                out.append({"id": cid, "unit": unit, "name": NAMES.get(unit, unit),
                            "text": r["text"], "dur": int(r["dur"] or 0),
                            "t": int(r["t"] or 0), "review": review})
            return Response.json({"calls": out})

        if request.method == "GET" and path.endswith("/call-turns"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            cid = query.get("id") or ""
            if not VOICE_ID_RE.fullmatch(cid):
                return Response.json({"error": "id 非法"}, status=400)
            res = await self.env.DB.prepare(
                "SELECT role, text FROM messages WHERE user=? AND kind='transcript' "
                "AND hidden=1 AND client_id LIKE ? ORDER BY id LIMIT 200"
            ).bind(user, f"{cid}:t%").all()
            turns = [{"who": r["role"], "text": r["text"]} for r in res.results]
            return Response.json({"turns": turns})

        if request.method == "GET" and path.endswith("/metrics"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            pro = await self.env.DB.prepare(
                "SELECT COUNT(*) n, COALESCE(SUM(EXISTS(SELECT 1 FROM messages m "
                "WHERE m.user=jobs.user AND m.unit=jobs.unit AND m.role='me' AND m.kind='text' "
                "AND m.t>jobs.updated_at AND m.t<jobs.updated_at+86400000)),0) r "
                "FROM jobs WHERE kind='proactive' AND state='done'").first()
            stats = await self.env.DB.prepare(
                "SELECT COUNT(*) c, COALESCE(SUM(dur),0) ms, "
                "COALESCE(SUM(CASE WHEN text LIKE 'Class call%' THEN 1 ELSE 0 END),0) cc, "
                "COUNT(DISTINCT CASE WHEN text LIKE 'Class call%' THEN user END) cu "
                "FROM messages WHERE kind='call'").first()
            got = await self.env.DB.prepare(
                "SELECT COUNT(DISTINCT user) n FROM conversations "
                "WHERE proactive_sent>0 OR proactive_last_at>0").first()
            notif = await self.env.DB.prepare("SELECT notif, COUNT(*) n FROM prefs GROUP BY notif").all()
            return Response.json({
                "proactive": {"sent": pro["n"], "replied_24h": pro["r"]},
                "users": {"registered": len(await auth.load_users()), "got_proactive": got["n"]},
                "class": {"calls": stats["cc"], "users": stats["cu"]},
                "notif": {r["notif"]: r["n"] for r in notif.results},
                "voice_minutes": stats["ms"] // 60000,
            })

        # ── presence ─────────────────────────────────────────────────────
        if request.method == "POST" and (path.endswith("/ping") or path.endswith("/away")):
            try:
                body = await request.json()
            except Exception:
                body = {}
            dev = str(body.get("d") or "anon")[:64]
            now = convo.now_ms()
            await convo.touch_device(self.env, user, dev, now, path.endswith("/ping"))
            if path.endswith("/away"):
                task = run_in_background(self._push_user(self.env, user))
                wait_until(task)
            return Response.json({"ok": True})

        # ── channel history for voice calls: the server owns it ─────────
        if request.method == "POST" and path.endswith("/token"):
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            unit = body.get("unit")
            if unit not in UNITS and unit not in PERSONAS:
                return Response.json(
                    {"error": f"unit 必须是 {sorted(UNITS | PERSONAS)} 之一"}, status=400)
            practice = bool(body.get("practice"))
            if practice and unit not in UNITS:
                return Response.json({"error": "class 只收 unit-XX"}, status=400)
            if user:
                q = await convo.stats(self.env, user)
                if q["voice"] >= q["cap"]:
                    return Response.json(
                        {"error": "本月的通话额度已用完，升级 Plus 可继续", "upgrade": True},
                        status=403)
            tz_offset = clamp_tz(body.get("tz"))
            if unit in PERSONAS:
                await convo.set_tz(self.env, user, tz_offset)
                history = _rows_to_hist(await convo.recent(self.env, user, unit, 30))
            else:
                history = [] if practice else sanitize_history(body.get("history"))
            life_state, contact, learned, rel = None, None, None, ""
            if unit in PERSONAS:
                contact = await _contact(self.env, unit) or {}
                life_state = life.settle(await life.load(self.env, user, unit),
                                         contact, cloud_npc.now_ms(), tz_offset)
                learned = await learner.load(self.env, user) if user else None
                rel = await _relation(self.env, user, unit, tz_offset) if user else ""
            class_note = ""
            if practice and user:
                data = await classwork.load(self.env, user) or {}
                rec = data.get(unit) if isinstance(data.get(unit), dict) else {}
                n = int(rec.get("n") or 0)
                lu, lr = classwork.last(data)
                if lu:
                    title = UNIT_LESSONS.get(lu, {}).get("title", "")
                    focus = (lr.get("focus") or "").strip()
                    class_note = f"上次课堂是「{title}」。" + (
                        f"上次想练：{focus}。" if focus else "")
                    class_note += "开场自然提一句上次，别重念开场白，也别重新自我介绍。"
                if n >= 1:
                    class_note += (f"这是用户第 {n + 1} 次上这个话题：同一个场景和目标，"
                                   "少给提示、多问一个更难的问题，别从头讲。")
            try:
                resp = await js_fetch(
                    AUTH_TOKENS_URL,
                    method="POST",
                    headers={"x-goog-api-key": env_key("GEMINI_API_KEY"),
                             "Content-Type": "application/json"},
                    body=json.dumps(build_token_payload(
                        unit, history, tz_offset, life_state, contact, practice,
                        VOICE_BY_ID["persona-Fiona"] if practice else None,
                        canon=(await moments.canon_context(self.env, unit)
                               if unit in PERSONAS else ""),
                        learner_state=learned,
                        class_note=class_note, rel_stage=rel)),
                )
                if resp.status != 200:
                    detail = await resp.text()
                    return Response.json(
                        {"error": "Gemini 拒绝签发", "status": resp.status,
                         "detail": detail[:400]}, status=502)
                data = await resp.json()
            except Exception as e:
                return Response.json(
                    {"error": "签发失败", "type": type(e).__name__,
                     "detail": str(e)[:300]}, status=502)
            return Response.json({"token": data["name"], "model": MODEL})

        # ── call review ──────────────────────────────────────────────────
        if request.method == "POST" and path.endswith("/call-review"):
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            unit = body.get("unit")
            if unit not in PERSONAS and unit not in UNITS:
                return Response.json({"error": "unit 只收 persona 或 unit"}, status=400)
            turns = clean_call_turns(body.get("turns"))
            if not any(t["who"] == "me" for t in turns):
                return Response.json({"error": "没有可点评的用户发言"}, status=400)
            prior = ""
            if unit in UNITS:
                prior = classwork.last(await classwork.load(self.env, user))[1].get("focus", "")
            try:
                out = await run_chain(call_review_messages(turns, prior))
            except RuntimeError as e:
                return Response.json({"error": str(e)}, status=502)
            raw = out.get("content", "")
            try:
                review = clean_review(_review_json(raw))
            except ValueError as e:
                print(f"call review parse failure unit={unit}: {e} raw={raw[:300]!r}")
                return Response.json({"error": "点评结果解析失败"}, status=502)
            if unit in UNITS:
                await classwork.mark(self.env, user, unit, convo.now_ms(),
                                     focus="；".join(review.get("focus") or []))
            raw_cid = str(body.get("call_id") or "")[:64]
            if VOICE_ID_RE.fullmatch(raw_cid):
                store_unit = "persona-Fiona" if unit in UNITS else unit
                await self.env.DB.prepare(
                    "INSERT INTO messages(user,unit,role,kind,text,t,client_id,hidden) "
                    "VALUES(?,?,'ai','review',?,?,?,1) "
                    "ON CONFLICT(user,unit,client_id) DO UPDATE SET text=excluded.text,t=excluded.t"
                ).bind(user, store_unit, json.dumps(review, ensure_ascii=False),
                       convo.now_ms(), f"rev:{raw_cid}").run()
            return Response.json(review)

        # ── profile ──────────────────────────────────────────────────────
        if request.method == "GET" and path.endswith("/me/stats"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            stats = await convo.stats(self.env, user)
            cls = await classwork.load(self.env, user) or {}
            done = [u for u in UNIT_LESSONS if u in cls]
            stats["abilities"] = [UNIT_LESSONS[u]["title"] for u in done][:3]
            stats["stage"] = ("For work" if any(
                UNIT_LESSONS[u]["chapter"] == "expression" for u in done)
                else "Start here" if done else "")
            nxt = next((u for u in UNIT_LESSONS if u not in cls), "")
            stats["next"] = UNIT_LESSONS.get(nxt, {}).get("title", "")
            stats["next_can_do"] = UNIT_LESSONS.get(nxt, {}).get("can_do", "")
            return Response.json(stats)

        if request.method == "POST" and path.endswith("/me/plan"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            plan = await convo.set_plan(self.env, user, str(body.get("plan") or "free"))
            return Response.json({"plan": plan, "cap": convo.CAP_MIN[plan] * 60})

        if request.method == "GET" and path.endswith("/profile"):
            if not user:
                return Response.json({"error": "请先登录"}, status=401)
            obj = await self.env.DATA.get(f"{user}/avatar.txt")
            avatar = (await obj.text()) if obj is not None else ""
            return Response.json({"user": user, "avatar": avatar})

        if request.method == "PUT" and path.endswith("/avatar"):
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            data = body.get("data") or ""
            if not (data.startswith("data:image/") and len(data) < 120_000):
                return Response.json({"error": "头像只收 120KB 内的图片 dataURL"}, status=400)
            await self.env.DATA.put(f"{user}/avatar.txt", data)
            return Response.json({"ok": True})

        # ── Web Push ─────────────────────────────────────────────────────
        if request.method == "GET" and path.endswith("/push/pubkey"):
            return Response(vapid_pubkey(self.env), headers={"Content-Type": "text/plain"})

        if request.method == "POST" and path.endswith("/push/subscribe"):
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            endpoint = str(body.get("endpoint") or "")
            keys = body.get("keys") or {}
            dh = str(keys.get("p256dh") or "")
            au = str(keys.get("auth") or "")
            if not endpoint.startswith("https://") or not dh or not au:
                return Response.json({"error": "订阅缺 endpoint/keys(p256dh,auth)"}, status=400)
            dev = str(body.get("d") or "")[:64]
            subs = [dict(s) for s in await _load_subs(self.env, user)
                    if s.get("endpoint") != endpoint
                    and not (dev and s.get("d") == dev)
                    and not (dev and not s.get("d"))][:19]
            subs.append({"endpoint": endpoint, "keys": {"p256dh": dh, "auth": au},
                         **({"d": dev} if dev else {})})
            await _save_subs(self.env, user, subs)
            print(f"[push] {user} subscribe d={dev or '-'} total={len(subs)}")
            return Response.json({"ok": True, "count": len(subs)})

        if request.method == "PUT" and path.endswith("/prefs"):
            try:
                body = await request.json()
            except Exception:
                return Response.json({"error": "请求体不是合法 JSON"}, status=400)
            notif = body.get("notif")
            if notif not in ("off", "ticker", "preview"):
                return Response.json({"error": "notif 只收 off/ticker/preview"}, status=400)
            await convo.set_notif(self.env, user, notif)
            return Response.json({"ok": True, "notif": notif})

        # ── static assets ────────────────────────────────────────────────
        if request.method in ("GET", "HEAD"):
            res = await self.env.ASSETS.fetch(request)
            p = urlsplit(str(request.url)).path
            kind = p.rsplit(".", 1)[-1].lower() if "." in p.rsplit("/", 1)[-1] else ""
            long_c = kind in ("js", "css", "m4a", "webp", "jpg", "jpeg", "png", "svg", "ico")
            versioned = bool(urlsplit(str(request.url)).query)
            if p.endswith("sw.js"):
                cc = "no-cache"
            elif kind == "html" or p.endswith("/"):
                cc = "no-cache"
            elif long_c:
                cc = ("public, max-age=31536000, immutable" if versioned
                      else "public, max-age=86400, stale-while-revalidate=604800")
            else:
                return res
            headers = {k: v for k, v in res.headers.items()
                       if k.lower() != "cache-control"}
            headers["cache-control"] = cc
            return Response(res.body, status=res.status, headers=headers)

        return Response.json({"error": "用 POST"}, status=405)

    # ── scheduler: every cron runs the same idempotent drain ────────────
    async def scheduled(self, controller, *rest):
        await self.drain(self.env)

    async def drain(self, env) -> None:
        bind_worker_env(env)
        auth.bind_r2(env)
        now = convo.now_ms()
        try:
            await self._reconcile_once(env, now)
        except Exception as e:
            print(f"[drain] reconcile failed: {type(e).__name__}: {str(e)[:120]}")
        try:
            await convo.recover(env, now)
        except Exception as e:
            print(f"[drain] recover failed: {type(e).__name__}: {str(e)[:120]}")
        try:
            await self._ensure_recurring(env, now)
        except Exception as e:
            print(f"[drain] ensure failed: {type(e).__name__}: {str(e)[:120]}")
        try:
            for job in await convo.claim_jobs(env, now, limit=3):
                await self._run_job(env, job)
        except Exception as e:
            print(f"[drain] jobs failed: {type(e).__name__}: {str(e)[:120]}")
        try:
            await self._push_sweep(env)
        except Exception as e:
            print(f"[drain] push failed: {type(e).__name__}: {str(e)[:120]}")
        try:
            await convo.heartbeat(env, now)
        except Exception as e:
            print(f"[drain] health failed: {type(e).__name__}: {str(e)[:120]}")

    async def _reconcile_once(self, env, now: int) -> None:
        if await convo.jobs_migrated(env):
            return
        await convo.reconcile(env, now)
        await convo.mark_jobs_migrated(env, now)
        print("[drain] reconciled legacy turns -> jobs")

    async def _ensure_recurring(self, env, now: int) -> None:
        # Watchdog: revive missing/done/dead recurring jobs. Runs every ~10 min,
        # rotating HEAVY_USERS_PER_TICK users to stay under the subrequest budget.
        if not await convo.ensure_due(env, now):
            return
        await convo.mark_ensured(env, now)
        users = list(await _load_users(env))
        if users:
            k = int(now // convo.ENSURE_MS) % len(users)
            users = (users[k:] + users[:k])[:HEAVY_USERS_PER_TICK]
        contacts = {}
        for unit in sorted(PERSONAS):
            contacts[unit] = await _contact(env, unit) or {}
        try:
            await convo.ensure_job(env, "", "", "moment_canon", "mcanon:global",
                                   now + 86400_000, now)
        except Exception as e:
            print(f"[drain] ensure moment_canon failed: {type(e).__name__}: {str(e)[:120]}")
        for user in users:
            try:
                tz = int((await convo.prefs(env, user))["tz_offset"])
                for unit in sorted(PERSONAS):
                    if isinstance(contacts[unit].get("proactive"), dict):
                        await convo.ensure_job(env, user, unit, "proactive_tick",
                                               f"ptick:{user}:{unit}",
                                               now + convo.TICK_MS, now)
                    await convo.ensure_job(env, user, unit, "life_day",
                                           f"lifeday:{user}:{unit}",
                                           life.next_midnight_ms(now, tz) + 60_000, now)
            except Exception as e:
                print(f"[drain] ensure {user} failed: {type(e).__name__}: {str(e)[:120]}")

    async def _kick_due(self, env, user: str, unit: str) -> None:
        now = convo.now_ms()
        job = await convo.due_job(env, user, unit, now)
        if not job:
            return
        job = await convo.claim_job(env, job["id"], now)
        if not job:
            return
        task = run_in_background(self._run_job(env, job))
        wait_until(task)

    async def _run_job(self, env, job: dict) -> None:
        try:
            kind = job["kind"]
            if kind == "proactive_tick":
                await self._proactive_job(env, job)
            elif kind == "life_day":
                await self._life_job(env, job)
            elif kind == "level_tick":
                await self._level_job(env, job)
            elif kind == "moment_react":
                await self._moment_react_job(env, job)
            elif kind == "moment_reply":
                await self._moment_reply_job(env, job)
            elif kind == "moment_echo":
                await self._moment_echo_job(env, job)
            elif kind == "moment_canon":
                await self._moment_canon_job(env, job)
            else:
                await self._run_turn_job(env, job)
        except Exception as e:
            now = convo.now_ms()
            print(f"[job] {job.get('kind')} {job.get('user')}/{job.get('unit')} crashed: "
                  f"{type(e).__name__}: {str(e)[:160]}")
            await convo.retry(env, job, now, f"{type(e).__name__}: {str(e)[:160]}")

    async def _ctx(self, env, user: str, unit: str):
        contact = await _contact(env, unit)
        tz = int((await convo.prefs(env, user))["tz_offset"])
        return contact, tz

    async def _proactive_job(self, env, job: dict) -> None:
        now = convo.now_ms()
        user, unit = job["user"], job["unit"]
        contact, tz = await self._ctx(env, user, unit)
        if not contact:
            await convo.retry(env, job, now, "contact missing")
            return
        nxt = await convo.proactive_tick(env, user, unit, contact, now, tz)
        await convo.reschedule(env, job["id"], nxt, now)

    async def _life_job(self, env, job: dict) -> None:
        now = convo.now_ms()
        user, unit = job["user"], job["unit"]
        contact, tz = await self._ctx(env, user, unit)
        if contact:
            try:
                lif = await life.load(env, user, unit)
                if life.needs_day(lif, now, tz):
                    lif = life.mark_attempt(life.settle(lif, contact, now, tz), now)
                    await life.save(env, user, unit, lif)
                    hist = _rows_to_hist(await convo.recent(env, user, unit, 12))
                    out = await run_chain(life.day_messages(
                        unit, contact, lif, sanitize_history(hist), now))
                    day = life.parse_day(out.get("content") or "")
                    await life.save(env, user, unit,
                                    life.apply_day(lif, day, life.day_stamp(now, tz), now))
                    print(f"[life] {user}/{unit} day rolled events={len(day['events'])}")
            except Exception as e:
                print(f"[life] {user}/{unit} day failed: {type(e).__name__}: {str(e)[:120]}")
                await convo.retry(env, job, now, f"{type(e).__name__}: {str(e)[:120]}")
                return
        nxt = life.next_midnight_ms(now, tz) + int(random.random() * 30 * 60_000)
        await convo.reschedule(env, job["id"], nxt, now)

    async def _level_job(self, env, job: dict) -> None:
        now = convo.now_ms()
        user = job["user"]
        state = await learner.load(env, user)
        rows = await convo.recent_user_all(env, user, 20)
        if learner.new_since(rows, state["last_id"]) < learner.MIN_NEW:
            await convo.finish(env, job["id"], now)
            return
        try:
            out = await run_chain(learner.analyzer_messages(rows))
            parsed = learner.parse(out.get("content") or "")
            last_id = max(int(r["id"]) for r in rows)
            state = learner.apply(state, parsed, last_id, now)
            await learner.save(env, user, state)
            print(f"[learner] {user} band={state['band']} conf={state['conf']} "
                  f"recycle={len(state['recycle'])}")
        except Exception as e:
            print(f"[learner] {user} analyze failed: {type(e).__name__}: {str(e)[:120]}")
        await convo.finish(env, job["id"], now)

    async def _moment_react_job(self, env, job: dict) -> None:
        user, unit = job["user"], job["unit"]
        contact, tz = await self._ctx(env, user, unit)
        payload = json.loads(job.get("payload") or "{}")
        moment_id = str(payload.get("moment_id") or "")
        if contact and moment_id:
            await moments.react_to_post(env, user, unit, moment_id, contact, tz)
        await convo.finish(env, job["id"], convo.now_ms())

    async def _moment_reply_job(self, env, job: dict) -> None:
        user, unit = job["user"], job["unit"]
        contact, tz = await self._ctx(env, user, unit)
        payload = json.loads(job.get("payload") or "{}")
        moment_id = str(payload.get("moment_id") or "")
        parent_id = int(payload.get("parent_id") or 0)
        if contact and moment_id and parent_id:
            await moments.reply_to_comment(
                env, user, unit, moment_id, parent_id,
                str(payload.get("text") or ""), contact, tz)
        await convo.finish(env, job["id"], convo.now_ms())

    async def _moment_echo_job(self, env, job: dict) -> None:
        await moments.generate_echo(env, job["user"], job["unit"])
        await convo.finish(env, job["id"], convo.now_ms())

    async def _moment_canon_job(self, env, job: dict) -> None:
        now = convo.now_ms()
        made = await moments.generate_canon(env, now)
        print(f"[moment] canon published={made}")
        await convo.reschedule(env, job["id"], now + 7 * 86400_000, now)

    async def _run_turn_job(self, env, job: dict) -> None:
        now = convo.now_ms()
        user, unit, kind = job["user"], job["unit"], job["kind"]
        contact, tz = await self._ctx(env, user, unit)
        if not contact:
            await convo.retry(env, job, now, "contact missing")
            return
        conv = await convo.load(env, user, unit, now)
        if kind == "welcome" and await convo.has_unit_messages(env, user, unit):
            await convo.finish(env, job["id"], now)
            return
        if kind != "welcome" and convo.status(contact, conv, user, unit, now, tz) == "offline":
            due = convo.wake_at(contact, now, tz) + (convo.reply_delay(contact, "active") or 5000)
            await convo.defer(env, job, due, now)
            return
        turn = await convo.claim_turn(env, user, unit, now)
        if not turn:
            await convo.defer(env, job, now + 2000, now)
            return
        try:
            hist = _rows_to_hist(await convo.recent(env, user, unit, 30))
            lif = life.settle(await life.load(env, user, unit), contact, now, tz)
            canon = await moments.canon_context(env, unit)
            learned = await learner.load(env, user)
            msgs = to_messages(unit, hist, tz, lif, contact, canon, learned,
                               rel_stage=await _relation(env, user, unit, tz),
                               stickers=STICKERS if kind in ("reply", "burst") else None)
            if kind == "proactive":
                try:
                    unans = int(json.loads(job.get("payload") or "{}").get("unans") or 0)
                except Exception:
                    unans = 0
                msgs.append({"role": "user",
                             "content": PRO_REQ_LOW if unans >= 1 else PRO_REQ})
            elif kind == "burst":
                msgs.append({"role": "user", "content": BURST_REQ})
            elif kind == "welcome":
                if msgs and msgs[-1].get("content") == "(Wait for the user to start.)":
                    msgs.pop()
                msgs.append({"role": "user", "content": WELCOME_REQ.format(
                    part=_part_of_day(now, tz))})
            out = await run_chain(msgs)
            parsed = parse_chat(out.get("content") or "")
            allow = learner.allow_for(learned["band"])
            if allow and parsed["reply"]:
                bad = learner.off_list(parsed["reply"], allow)
                if bad:
                    simple = await _simplify_reply(parsed["reply"], allow)
                    if simple:
                        parsed["reply"] = simple
                        print(f"[simplify] {user}/{unit} band={learned['band']} "
                              f"out={bad[:4]}")
            sticker = parsed.get("sticker") or ""
            if sticker not in STICKER_IDS or kind not in ("reply", "burst"):
                sticker = ""
            parts = split_reply(unit, json.dumps(
                {"reply": parsed["reply"], "energy": parsed["energy"]}))
            if not parts and not sticker:
                raise RuntimeError("empty reply")
            if kind in ("proactive", "welcome") and len(parts) > 1:
                parts = [" ".join(parts)]
            if sticker:
                parts.append({"kind": "sticker", "text": sticker})
            done = convo.now_ms()
            glow = int((contact.get("glow") or 15) * 60_000)
            ok = await convo.complete(env, user, unit, turn, parts, done, glow,
                                      job["id"], proactive=(kind == "proactive"))
            if not ok:
                print(f"[turn] {user}/{unit} superseded, discard")
                return
            await life.save(env, user, unit,
                            life.apply_chat(lif, parse_chat(out.get("content") or ""), done))
            if kind == "reply":
                await self._maybe_burst(env, user, unit, contact, job, done)
                await moments.schedule_echo(env, user, unit, done)
            elif kind == "burst":
                await self._maybe_burst(env, user, unit, contact, job, done, follow=True)
            await self._push_unit(env, user, unit)
            print(f"[turn] {user}/{unit} kind={kind} bubbles={len(parts)}")
        except Exception as e:
            await convo.release_turn(env, user, unit, turn, now)
            print(f"[turn] {user}/{unit} failed: {type(e).__name__}: {str(e)[:160]}")
            if (kind == "welcome"
                    and int(job.get("attempts") or 0) >= convo.JOB_MAX_ATTEMPTS.get("welcome", 3)):
                await self._welcome_fallback(env, user, unit)
                await convo.finish(env, job["id"], convo.now_ms())
            else:
                if (kind == "reply"
                        and int(job.get("attempts") or 0) >= int(job.get("max_attempts") or 4)):
                    last = await convo.last_text(env, user, unit)
                    if last and last["role"] == "me":
                        await convo.append(env, user, unit, "ai",
                                           "抱歉，我这边刚才卡住了，晚点再找你。", now,
                                           kind="text", client_id=f"fail:{job['id']}")
                        await self._push_unit(env, user, unit)
                await convo.retry(env, job, now, f"{type(e).__name__}: {str(e)[:160]}")

    async def _welcome_fallback(self, env, user: str, unit: str) -> None:
        """模型链始终失败时的兜底：保证新用户一定收到第一条，绝不静默。"""
        now = convo.now_ms()
        name = unit.split("-", 1)[-1].capitalize()
        await convo.ensure(env, user, unit, now)
        await env.DB.prepare(
            "INSERT INTO messages(user,unit,role,kind,text,t,client_id) "
            "VALUES(?,?,'ai','text',?,?,?) "
            "ON CONFLICT(user,unit,client_id) DO NOTHING"
        ).bind(user, unit, WELCOME_FALLBACK.format(name=name), now,
               f"welcome-fallback:{user}:{unit}").run()
        await self._push_unit(env, user, unit)

    async def _maybe_burst(self, env, user, unit, contact, job, now, follow=False):
        chance, cap = contact.get("burst") or [0, 0]
        try:
            cap = int(cap)
        except (TypeError, ValueError):
            cap = 0
        if cap <= 0:
            return
        parent = job["dedupe_key"]
        n = 1
        if follow:
            try:
                payload = json.loads(job.get("payload") or "{}")
            except Exception:
                payload = {}
            n = int(payload.get("n") or 1) + 1
            parent = payload.get("parent") or parent
            if n > cap:
                return
        if random.random() >= float(chance or 0):
            return
        await convo.enqueue(env, user, unit, "burst",
                            now + 2000 + int(random.random() * 6000),
                            f"burst:{user}:{unit}:{parent}:{n}",
                            {"n": n, "parent": parent}, now)

    async def _push_sweep(self, env) -> None:
        for user in await convo.users_with_unpushed(env, 5):
            await self._push_user(env, user)

    async def _push_user(self, env, user: str) -> None:
        for unit in sorted(PERSONAS):
            await self._push_unit(env, user, unit)

    async def _push_unit(self, env, user: str, unit: str) -> None:
        now = convo.now_ms()
        cutoff = await convo.max_msg_id(env, user, unit)
        pref = await convo.prefs(env, user)
        if pref["notif"] == "off":
            await convo.mark_pushed(env, user, unit, now, cutoff)
            return
        conv = await convo.load(env, user, unit, now)
        nxt = await convo.next_push(env, user, unit, int(conv["user_seen_seq"] or 0))
        if not nxt:
            await convo.mark_pushed(env, user, unit, now, cutoff)  # nothing new to notify
            return
        if await convo.visible_devices(env, user, now):
            await convo.mark_pushed(env, user, unit, now, int(conv["user_seen_seq"] or 0))
            return  # in the app; /away will retry
        subs = await _load_subs(env, user)
        if not subs:
            await convo.mark_pushed(env, user, unit, now, cutoff)
            return
        payload = {"title": NAMES.get(unit, unit),
                   "body": nxt["text"] if pref["notif"] == "preview" else "给你发来一条新消息",
                   "unit": unit}
        keep, gone, codes = [], [], []
        for sub in subs:
            try:
                res = await env.PUSHER.fetch(
                    "https://pusher.local/send", method="POST",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"subscription": sub, "payload": payload},
                                    ensure_ascii=False))
                code = int((await res.json()).get("statusCode") or 0)
            except Exception as e:
                code = 0
                print(f"[push] send failed: {type(e).__name__} {str(e)[:120]}")
            codes.append(code)
            if code in (404, 410):
                gone.append(sub.get("endpoint"))
            else:
                keep.append(sub)
        if gone:
            await _save_subs(env, user, keep)
        print(f"[push] {user}/{unit} targets={[(s.get('d') or '-', c) for s, c in zip(subs, codes)]}")
        if codes and all(c == 0 or c >= 500 for c in codes) and keep:
            await convo.bump_push_attempts(env, user, unit, now)
            return  # transient failure: retry next tick
        await convo.mark_pushed(env, user, unit, now, cutoff)
