"""Shared paths, model names and local secret loading."""
import os
import ssl

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_STORE = os.path.join(ROOT, "var", "media", "store.json")
TEXT_MODEL = "agnes-3.0-flash"
IMAGE_MODEL = "agnes-image-2.5-flash"
TEXT_URL = "https://apihub.agnes-ai.com/v1/chat/completions"
IMAGE_URL = "https://apihub.agnes-ai.com/v1/images/generations"
R2_BUCKET = "fluentchat-data"
D1_NAME = "fluentchat"


def dev_key(name):
    if os.environ.get(name):
        return os.environ[name]
    path = os.path.join(ROOT, ".dev.vars")
    if not os.path.exists(path):
        return ""
    with open(path) as f:
        for line in f:
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    return ""


def ssl_context():
    ctx = ssl.create_default_context()
    for cafile in ("/etc/ssl/cert.pem", "/private/etc/ssl/cert.pem"):
        if os.path.exists(cafile):
            try:
                ctx.load_verify_locations(cafile)
            except Exception:
                pass
            break
    return ctx


SSL_CTX = ssl_context()
