"""学习者水平状态：估出用户英语水平，给对话一个「略高于他」的难度。

分工：慢环 job（worker._level_job）读最近消息、调模型估水平、写回本模块；
本模块只做纯逻辑——归一化、难度规格渲染、词表外检测、解析与合并。状态存
R2 {user}/learner.json，和 life / 历史同一约定；不碰 workers、不碰模型。

标尺按中国学习者重定：不看 CEFR 抽象档，看「中国教材里学没学过」。最低档 K
= 纯小学核心词，给一张硬白名单，只有这些词（加人名/数字）能出现，超了就触发
简化重写。J = 初中；H = 高中以上。
"""

import json
import re

from backend.prompt_data import PROMPTS

BANDS = ["K", "J", "H"]

# CEFR（分析模型输出）→ 我们的档。偏低映射：只有足够证据才离开纯小学。
_CEFR_TO_BAND = {"A0": "K", "A1": "K", "A2": "K", "B1": "J", "B2": "J", "C1": "H"}

DEFAULT_BAND = "K"
MAX_RECYCLE = 8
MAX_NOTE = 200
MIN_NEW = 3

# 纯小学核心词表：中国小学英语里出现过的词 + 最常用的变形。只用这些词（加人名/数字）。
PRIMARY = frozenset("""
a an the i you he she it we they me him her us them my your his its our their
this that these those some any all many much few little every each no not
be am is are was were been being have has had do does did done
can could will would shall should may might must
go goes went gone going come comes came coming get gets got getting
make makes made making take takes took taken taking give gives gave given giving
put puts putting eat eats ate eaten eating drink drinks drank drunk drinking
sleep sleeps slept sleeping wake wakes woke woken waking run runs ran running
walk walks walked walking sit sits sat sitting stand stands stood standing
love loves loved liking like likes liked want wants wanted wanting need needs needed
help helps helped helping look looks looked looking see sees saw seen seeing
watch watches watched watching hear hears heard hearing speak speaks spoke spoken speaking
say says said saying tell tells told telling ask asks asked asking answer answers answered
read reads reading write writes wrote written writing learn learns learned learning
teach teaches taught teaching work works worked working play plays played playing
buy buys bought buying sell sells sold selling open opens opened close closes closed
start starts started stop stops stopped finish finishes finished live lives lived living
stay stays stayed meet meets met meeting call calls called calling talk talks talked talking
think thinks thought thinking know knows knew known feel feels felt feeling
find finds found finding use uses used using wait waits waited bring brings brought
send sends sent keep keeps kept let lets let begin begins began become becomes became
change changes changed turn turns turned move moves moved try tries tried
good better best bad worse worst big small long short new old young
hot cold warm cool happy sad tired hungry thirsty busy free easy hard
fast slow nice fine great beautiful clean dirty right wrong same different
first last next more most high low early late near far ready sorry sure ok okay
hello hi bye goodbye yes yeah please thanks thank
time day days week month year morning afternoon evening night today tomorrow yesterday now
home house room door window school class teacher student friend friends family
mother father mom dad brother sister son daughter baby boy girl man woman
people person name names water food rice bread milk coffee tea egg eggs meat fish
fruit apple banana book books pen bag phone computer car bus train bike road street
city town country world sun moon sky rain snow wind tree flower dog cat bird animal
hand hands head eye eyes ear mouth face foot body heart
job money shop store office hospital park game games music song movie story
word words question idea way thing things part end life
one two three four five six seven eight nine ten
red blue green yellow black white brown pink orange
monday tuesday wednesday thursday friday saturday sunday
and but or so because if when where what who why how which then also too very just only
again here there soon still always never sometimes maybe well really about after before
under over up down out into by near between with without for from of to in on at
lot lots kind kind of
""".split())

_NAMES = frozenset({"leo", "chole", "sam", "fiona"})
_SUFFIXES = ("ing", "est", "er", "ly", "ed", "es", "s", "d")


def default() -> dict:
    return {"band": DEFAULT_BAND, "conf": 0.2, "last_id": 0,
            "analyses": 0, "recycle": [], "note": "", "updated_at": 0}


def _clamp_conf(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(max(0.0, min(1.0, float(value))), 2)
    return 0.0


def _band(value) -> str:
    s = str(value or "").strip().upper()[:1]
    return s if s in BANDS else ""


def _level(value) -> str:
    s = str(value or "").strip().upper()[:2]
    return s if s in _CEFR_TO_BAND else ""


def _clean(items, cap: int, width: int) -> list[str]:
    out: list[str] = []
    for item in items or []:
        s = str(item or "").strip()[:width]
        if s and s not in out:
            out.append(s)
    return out[:cap]


def normalize(raw) -> dict:
    """坏数据一律降级成默认档，不抛。"""
    state = default()
    if not isinstance(raw, dict):
        return state
    band = _band(raw.get("band"))
    if band:
        state["band"] = band
    state["conf"] = _clamp_conf(raw.get("conf"))
    for key in ("last_id", "analyses", "updated_at"):
        try:
            state[key] = max(0, int(raw.get(key) or 0))
        except (TypeError, ValueError):
            state[key] = 0
    if isinstance(raw.get("recycle"), list):
        state["recycle"] = _clean(raw["recycle"], MAX_RECYCLE, 40)
    state["note"] = str(raw.get("note") or "").strip()[:MAX_NOTE]
    return state


async def load(env, user: str) -> dict:
    try:
        obj = await env.DATA.get(f"{user}/learner.json")
        return normalize(json.loads(await obj.text()) if obj is not None else {})
    except Exception as e:
        print(f"[learner] {user} read failed: {type(e).__name__}: {e}")
        return default()


async def save(env, user: str, state: dict) -> None:
    await env.DATA.put(f"{user}/learner.json",
                       json.dumps(normalize(state), ensure_ascii=False))


def allow_for(band: str):
    """最低档给硬词表白名单；更高档返回 None（走软约束）。"""
    return PRIMARY if _band(band) == "K" else None


def render(state: dict) -> str:
    """难度规格块，直接拼进 persona 的 system prompt。"""
    st = normalize(state)
    if st["band"] == "K":
        lines = [
            "# Their English",
            ("They know only basic primary-school English. Use only the words listed "
             "below, plus names and numbers. No slang, idioms, or phrasal verbs "
             "beyond 'get up' and 'go out'. If a word you want isn't on the list, say "
             "the same thing with listed words, or describe it in plain terms."),
            "Allowed words: " + " ".join(sorted(PRIMARY)),
        ]
    elif st["band"] == "J":
        lines = [
            "# Their English",
            ("They're comfortable with everyday junior-high English. Use common "
             "everyday words, simple past and future, common modals. No slang or "
             "idioms."),
        ]
    else:
        lines = [
            "# Their English",
            "They handle everyday English well. Keep it natural and clear; no slang or idioms.",
        ]
    if st["recycle"]:
        lines.append("You can reuse these naturally when it fits: "
                     + ", ".join(st["recycle"][:5]) + ".")
    if st["note"]:
        lines.append(st["note"])
    return "\n".join(lines)


def _expand(text: str) -> str:
    t = text.replace("’", "'")
    t = re.sub(r"n't\b", " not", t)
    t = re.sub(r"'re\b", " are", t)
    t = re.sub(r"'m\b", " am", t)
    t = re.sub(r"'ll\b", " will", t)
    t = re.sub(r"'ve\b", " have", t)
    t = re.sub(r"'d\b", " would", t)
    return re.sub(r"'s\b", "", t)


def _ok(word: str, allow: frozenset) -> bool:
    if word in allow or word in _NAMES or word.isdigit():
        return True
    for suf in _SUFFIXES:
        if len(word) > len(suf) + 1 and word.endswith(suf):
            base = word[: -len(suf)]
            if base in allow or base + "e" in allow:
                return True
            if len(base) >= 2 and base[-1] == base[-2] and base[:-1] in allow:
                return True
    return False


def off_list(text: str, allow: frozenset) -> list[str]:
    """返回超出词表的词（用于触发简化重写）。"""
    bad: list[str] = []
    for word in re.findall(r"[A-Za-z]+", _expand(text)):
        if not _ok(word.lower(), allow):
            bad.append(word)
    return bad


def analyzer_messages(rows: list) -> list[dict]:
    texts = [str(r["text"] or "").strip() for r in rows if str(r["text"] or "").strip()]
    sample = "\n".join(f"- {t[:300]}" for t in texts[-15:]) or "(nothing yet)"
    return [
        {"role": "system", "content": PROMPTS["learner"]},
        {"role": "user", "content": "Recent messages from them, oldest to newest:\n" + sample},
    ]


def _json_obj(raw: str) -> dict:
    s = (raw or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[A-Za-z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
    except Exception:
        match = re.search(r"\{.*\}", s, re.S)
        try:
            obj = json.loads(match.group(0)) if match else {}
        except Exception:
            obj = {}
    return obj if isinstance(obj, dict) else {}


def parse(raw: str) -> dict:
    """解析慢环模型输出；CEFR 映射到 K/J/H，坏数据给空，绝不抛。"""
    obj = _json_obj(raw)
    return {"band": _CEFR_TO_BAND.get(_level(obj.get("level")), ""),
            "conf": _clamp_conf(obj.get("confidence")),
            "recycle": _clean(obj.get("struggled"), 3, 40),
            "note": str(obj.get("note") or "").strip()[:MAX_NOTE]}


def apply(state: dict, parsed: dict, last_id: int, now: int) -> dict:
    """合并一次估计：单次最多移动一档，置信度不足则不动。"""
    st = normalize(state)
    band, conf = parsed.get("band"), _clamp_conf(parsed.get("conf"))
    if band and conf >= 0.5 and band in BANDS:
        cur, tgt = BANDS.index(st["band"]), BANDS.index(band)
        if tgt != cur:
            st["band"] = BANDS[cur + (1 if tgt > cur else -1)]
    st["conf"] = conf
    fresh = _clean(parsed.get("recycle"), 3, 40)
    if fresh:
        st["recycle"] = _clean(st["recycle"] + fresh, MAX_RECYCLE, 40)
    if parsed.get("note"):
        st["note"] = str(parsed["note"])[:MAX_NOTE]
    st["last_id"] = max(int(st["last_id"]), int(last_id))
    st["analyses"] += 1
    st["updated_at"] = int(now)
    return st


def new_since(rows: list, last_id: int) -> int:
    return sum(1 for r in rows if int(r["id"]) > int(last_id))
