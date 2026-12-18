"""用户认证：注册 / 登录 / 登出 / 找回密码，用户表落 R2 的 users.json。

模式抄自 argus/api_auth.py。20 人以内的私有服务：
- 密码 salt+sha256 混存（registry 只存盐水串，不存明文，也不还原）
- 会话身份靠 cookie（fluentchat_user_v1=<身份>）：登录时种、登出时清，
  浏览器每次请求自动带上。Max-Age 一年常驻，不用每次重开都登。
- 身份是邮箱或旧用户名：含 @ 的按邮箱小写归一，其余沿用旧用户名规则。
  旧用户名只留字母数字和 - _；邮箱额外允许 . + @，都不含 / 和空格
  （R2 key 是路径、cookie 要塞）。
- 找回密码：往邮箱发 6 位验证码，存在 R2 codes/<身份>.json，
  10 分钟过期、最多试 5 次。没有邮箱的旧账号只能人工重置。
"""

import hashlib
import json
import re
import secrets
import time

from workers import Response

from backend import mail

USERS_KEY = "users.json"
COOKIE = "fluentchat_user_v1"
CODE_TTL_MS = 600_000
CODE_TRIES = 5
CODE_COOLDOWN_MS = 60_000
MIN_PASSWORD = 6

# R2 key 是路径，斜杠会把命名空间劈开；留白/怪字符会让 cookie 和 key 都难用。
_ID_RE = re.compile(r"^[A-Za-z0-9_.+@-]{1,64}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

_env = None


def bind_r2(env) -> None:
    """entrypoint 加载时注入 users.json 的 R2 环境。"""
    global _env
    _env = env


class Bad(Exception):
    def __init__(self, detail: str, status: int = 400):
        self.detail = detail
        self.status = status


def norm_id(raw) -> str:
    """邮箱统一小写；旧用户名保持原样（历史上区分大小写）。"""
    s = str(raw or "").strip()
    return s.lower() if "@" in s else s


def _check_id(name: str) -> None:
    if not _ID_RE.match(name):
        raise Bad("用户名只能用字母数字和 - _ . + @，长度 1-64")
    if "@" in name and not _EMAIL_RE.match(name):
        raise Bad("邮箱格式不对")


async def load_users() -> dict:
    """读整张用户表。没建过就是空表（首次部署、注册第一个用户时）。"""
    if _env is None:
        return {}
    obj = await _env.DATA.get(USERS_KEY)
    if obj is None:
        return {}
    try:
        return json.loads(await obj.text())
    except Exception:
        # 读坏了当空表：让人能重新注册，而不是整个站都打不开。
        return {}


async def save_users(users: dict) -> None:
    await _env.DATA.put(USERS_KEY, json.dumps(users) + "\n")


def _digest(salt: str, password: str) -> str:
    return hashlib.sha256(f"{salt}:{password}".encode()).hexdigest()


def _code_hash(name: str, code: str) -> str:
    return hashlib.sha256(f"code:{name}:{code}".encode()).hexdigest()


_secure_cookie = True


def _cookie_header(value: str, secure: bool | None = None) -> dict:
    """Set-Cookie。SameSite=Lax 够同源站用；加上后端签 token 后推给 Chrome、
    Safari 线上就行。Max-Age 一年常驻；logout 用空值 + Max-Age=0 即当场过期。"""
    if secure is None:
        secure = _secure_cookie
    max_age = 31536000 if value else 0
    flags = "HttpOnly; SameSite=Lax" + ("; Secure" if secure else "")
    cookie = f"{COOKIE}={value}; Path=/; Max-Age={max_age}; {flags}"
    return {"set-cookie": cookie}


async def register(body: dict) -> Response:
    name = norm_id(body.get("username") or body.get("email"))
    password = body.get("password") or ""
    _check_id(name)
    if "@" not in name:
        raise Bad("请用邮箱注册")
    if len(password) < MIN_PASSWORD:
        raise Bad(f"密码至少 {MIN_PASSWORD} 位")
    users = await load_users()
    if name in users:
        raise Bad("这个邮箱已被注册" if "@" in name else "这个用户名已被注册", status=409)
    salt = secrets.token_hex(8)
    users[name] = {"salt": salt, "digest": _digest(salt, password)}
    await save_users(users)
    return Response.json({"ok": True, "user": name}, headers=_cookie_header(name))


async def login(body: dict) -> Response:
    name = norm_id(body.get("username") or body.get("email"))
    password = body.get("password") or ""
    users = await load_users()
    rec = users.get(name)
    # 用户名不存在与密码错误同一口径：别替别人确认了哪个用户名注册过。
    if not rec or rec.get("digest") != _digest(rec.get("salt", ""), password):
        raise Bad("用户名或密码不对", status=401)
    return Response.json({"ok": True, "user": name}, headers=_cookie_header(name))


async def logout() -> Response:
    return Response.json({"ok": True}, headers=_cookie_header(""))


async def recover(body: dict) -> Response:
    """发重置验证码。无论邮箱是否存在都回同一句，不泄露注册信息。"""
    name = norm_id(body.get("username") or body.get("email"))
    users = await load_users()
    if "@" in name and name in users:
        now = int(time.time() * 1000)
        key = f"codes/{name}.json"
        prev = await _env.DATA.get(key)
        try:
            sent_at = int(json.loads(await prev.text()).get("sent_at") or 0) if prev else 0
        except Exception:
            sent_at = 0
        if now - sent_at < CODE_COOLDOWN_MS:
            return Response.json({"ok": True})
        code = f"{secrets.randbelow(1_000_000):06d}"
        rec = {"hash": _code_hash(name, code),
               "exp": now + CODE_TTL_MS, "tries": 0, "sent_at": now}
        await _env.DATA.put(key, json.dumps(rec))
        sent = await mail.send_code(_env, name, code)
        if not sent:
            return Response.json({"ok": False, "error": "验证码发送失败，请稍后重试"}, status=502)
    return Response.json({"ok": True})


async def reset(body: dict) -> Response:
    name = norm_id(body.get("username") or body.get("email"))
    password = body.get("password") or ""
    code = str(body.get("code") or "").strip()
    if len(password) < MIN_PASSWORD:
        raise Bad(f"密码至少 {MIN_PASSWORD} 位")
    users = await load_users()
    await _consume_code(name, code)
    if name not in users:
        raise Bad("验证码不对或已过期")
    salt = secrets.token_hex(8)
    users[name].update({"salt": salt, "digest": _digest(salt, password)})
    await save_users(users)
    return Response.json({"ok": True})


async def _consume_code(name: str, code: str) -> None:
    key = f"codes/{name}.json"
    obj = await _env.DATA.get(key)
    if obj is None:
        raise Bad("验证码不对或已过期")
    try:
        rec = json.loads(await obj.text())
    except Exception:
        await _env.DATA.delete(key)
        raise Bad("验证码不对或已过期")
    if int(rec.get("exp") or 0) < int(time.time() * 1000):
        await _env.DATA.delete(key)
        raise Bad("验证码已过期")
    if not code or rec.get("hash") != _code_hash(name, code):
        rec["tries"] = int(rec.get("tries") or 0) + 1
        if rec["tries"] >= CODE_TRIES:
            await _env.DATA.delete(key)
        else:
            await _env.DATA.put(key, json.dumps(rec))
        raise Bad("验证码不对")
    await _env.DATA.delete(key)


def me(user: str) -> Response:
    return Response.json({"user": user})


async def resolve_user(request) -> str:
    """cookie → 身份，且必须在 users.json 里查到（表读不到就用假户名也不进）。"""
    raw = request.headers.get("cookie") or ""
    for part in raw.split(";"):
        k, _, v = part.strip().partition("=")
        if k != COOKIE or not v:
            continue
        users = await load_users()
        return v if v in users else ""
    return ""
