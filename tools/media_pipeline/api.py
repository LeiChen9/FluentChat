"""Thin Agnes API client: text, vision and image generation."""
import base64
import json
import mimetypes
import os
import time
import urllib.request

from .config import (IMAGE_MODEL, IMAGE_URL, SSL_CTX, TEXT_MODEL, TEXT_URL,
                     dev_key)


def data_ref(value):
    if value.startswith(("http://", "https://", "data:")):
        return value
    if os.path.isfile(value):
        mime = mimetypes.guess_type(value)[0] or "image/png"
        with open(value, "rb") as f:
            return "data:%s;base64,%s" % (mime, base64.b64encode(f.read()).decode())
    raise ValueError("not a URL or file: %s" % value[:80])


class Agnes:
    def __init__(self, key=None, text_model=TEXT_MODEL, image_model=IMAGE_MODEL):
        self.key = key or dev_key("AGNES_API_KEY")
        if not self.key:
            raise RuntimeError("AGNES_API_KEY is not configured")
        self.text_model = text_model
        self.image_model = image_model

    def _post(self, url, body, retries=4):
        last = None
        for attempt in range(retries):
            try:
                req = urllib.request.Request(
                    url, data=json.dumps(body).encode(),
                    headers={"Authorization": "Bearer " + self.key,
                             "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=300, context=SSL_CTX) as res:
                    return json.load(res)
            except Exception as e:
                last = e
                print("[api] retry %d: %s: %s" % (attempt + 1, type(e).__name__, str(e)[:100]))
                time.sleep(4)
        raise RuntimeError("request failed: %s: %s" % (type(last).__name__, last))

    def text(self, prompt, temperature=0.9):
        body = {"model": self.text_model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature}
        data = self._post(TEXT_URL, body)
        return data["choices"][0]["message"]["content"]

    def vision(self, prompt, images, temperature=0.1):
        content = [{"type": "text", "text": prompt}]
        for image in images:
            content.append({"type": "image_url",
                            "image_url": {"url": data_ref(image)}})
        body = {"model": self.text_model,
                "messages": [{"role": "user", "content": content}],
                "temperature": temperature}
        data = self._post(TEXT_URL, body)
        return data["choices"][0]["message"]["content"]

    def image(self, prompt, references=None, size="1K", ratio="3:4"):
        extra = {"response_format": "url"}
        if references:
            extra["image"] = [data_ref(x) for x in references[:3]]
        body = {"model": self.image_model, "prompt": prompt,
                "size": size, "ratio": ratio, "extra_body": extra}
        data = self._post(IMAGE_URL, body)
        item = (data.get("data") or [{}])[0]
        return str(item.get("url") or ""), str(item.get("b64_json") or "")


def download(url, path):
    if url.startswith("data:"):
        data = base64.b64decode(url.split(",", 1)[1])
        with open(path, "wb") as f:
            f.write(data)
        return len(data)
    last = None
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=90, context=SSL_CTX) as res:
                data = res.read()
            with open(path, "wb") as f:
                f.write(data)
            return len(data)
        except Exception as e:
            last = e
            time.sleep(3)
    raise RuntimeError("download failed: %s: %s" % (type(last).__name__, last))
