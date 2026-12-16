"""发信：优先用 Cloudflare 的 send_email 绑定（env.EMAIL），否则用 Resend
（env.RESEND_KEY），都没配就只记日志。

部署时二选一：
- Cloudflare Email Sending：send_email 绑定 + 发信域名（任意收件人需 Workers Paid）
- Resend 免费档：RESEND_KEY secret + 已验证域名
两种都需要 MAIL_FROM（发信地址，如 FluentChat <noreply@yourdomain>）。
本地未配置时不会真的发信；设 MAIL_DEBUG=1 可把验证码打到日志里方便自测。
"""

import json

from workers import fetch as js_fetch


async def send_code(env, to: str, code: str) -> bool:
    subject = "FluentChat 验证码"
    text = f"你的验证码是 {code}，10 分钟内有效。不是你操作的请忽略。"
    sender = getattr(env, "MAIL_FROM", "") or ""
    binding = getattr(env, "EMAIL", None)
    if binding and sender:
        await binding.send({"to": to, "from": sender, "subject": subject, "text": text})
        return True
    key = getattr(env, "RESEND_KEY", "") or ""
    if key and sender:
        resp = await js_fetch(
            "https://api.resend.com/emails", method="POST",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            body=json.dumps({"from": sender, "to": [to], "subject": subject, "text": text}))
        if resp.status == 200:
            return True
        print(f"[mail] resend {resp.status}: {(await resp.text())[:200]}")
        return False
    debug = getattr(env, "MAIL_DEBUG", "")
    print(f"[mail] not configured; {to} code={code if debug else '***'}")
    return False
