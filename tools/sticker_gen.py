"""Generate flat LINE-style sticker base art and compose text as SVG.

Usage:
  python3 tools/sticker_gen.py [--only tired,ok] [--upload]
"""
import argparse
import base64
import html
import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from media_pipeline.api import Agnes, download  # noqa: E402
from media_pipeline.publish import put_object, put_text  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "tools", "stickers.json")
OUT = os.path.join(ROOT, "var", "stickers")
COLORS = ["mint", "peach", "lavender", "sky blue", "butter yellow", "soft pink"]


def svg(base_png, text):
    data = base64.b64encode(open(base_png, "rb").read()).decode()
    return """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">
<image href="data:image/png;base64,%s" x="0" y="0" width="1024" height="1024" preserveAspectRatio="xMidYMid slice"/>
<rect x="72" y="824" width="880" height="136" rx="68" fill="#fffdf7" opacity="0.94"/>
<text x="512" y="912" text-anchor="middle" font-family="Chalkboard SE, Comic Sans MS, sans-serif" font-size="64" font-weight="700" fill="#3e362e">%s</text>
</svg>
""" % (data, html.escape(text))


def rasterize(svg_path, png_path):
    tmp = tempfile.mkdtemp(prefix="sticker-")
    subprocess.run(["qlmanage", "-t", "-s", "512", "-o", tmp, svg_path],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    src = os.path.join(tmp, os.path.basename(svg_path) + ".png")
    subprocess.run(["sips", "-Z", "240", src, "--out", png_path],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--upload", action="store_true")
    args = parser.parse_args()
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    specs = json.load(open(MANIFEST))
    base_dir = os.path.join(OUT, "base")
    svg_dir = os.path.join(OUT, "svg")
    os.makedirs(base_dir, exist_ok=True)
    os.makedirs(svg_dir, exist_ok=True)
    agnes = Agnes()
    for index, spec in enumerate(specs):
        if only and spec["id"] not in only:
            continue
        base = os.path.join(base_dir, spec["id"] + ".png")
        if not os.path.exists(base):
            prompt = (
                "LINE-style chat sticker base art, flat vector cartoon, cute cream-coloured "
                "cat with dot eyes and a tiny red scarf, thick clean outlines, soft pastel "
                "%s square background, subject centred in the upper three quarters. "
                "Expression and pose: %s. The pose must read clearly and fill the frame. "
                "2D flat colours, no gradients, no 3D, no gloss, not sycophantic, not oily. "
                "No text, no letters, no speech bubble, no border, no watermark."
                % (COLORS[index % len(COLORS)], spec["expression"]))
            url, b64 = agnes.image(prompt, size="1K", ratio="1:1")
            if not url and not b64:
                raise RuntimeError("no image for " + spec["id"])
            download(url or ("data:image/png;base64," + b64), base)
            print("base:", base)
            time.sleep(1)
        path = os.path.join(svg_dir, spec["id"] + ".svg")
        with open(path, "w") as f:
            f.write(svg(base, spec["text"]))
        print("svg:", path)
        if args.upload:
            asset_id = "sticker_" + spec["id"]
            png = os.path.join(OUT, "png", spec["id"] + ".png")
            os.makedirs(os.path.dirname(png), exist_ok=True)
            rasterize(path, png)
            put_object("media/" + asset_id, png, "image/png")
            put_text("media/" + asset_id + ".type", "image/png")
            print("uploaded:", asset_id)


if __name__ == "__main__":
    main()
