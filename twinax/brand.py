"""Branding: your own logo, name and accent colour on twinax's pages (login, menu bar, browser tab).

Stored in /opt/twinax/www/brand/ (served at /static/brand/), public because the login page needs it before anyone logs in.
"""
import base64, json, os, re

import core
import durable
from core import Fail, EXTRA_ROUTES

BRAND = "/opt/twinax/www/brand"
os.makedirs(BRAND, exist_ok=True)
TYPES = {"image/png": "png", "image/svg+xml": "svg", "image/jpeg": "jpg", "image/webp": "webp"}


def current():
    try:
        return json.load(open(BRAND + "/brand.json"))
    except (OSError, ValueError):
        return {}


def brand_set(c):
    core.need_admin(c.user)
    b, d = c.body, current()
    if b.get("reset"):
        for f in os.listdir(BRAND):
            os.remove(os.path.join(BRAND, f))
        return {}
    name = str(b.get("name") or "").strip()[:40]
    accent = str(b.get("accent") or "").strip()
    if accent and not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        raise Fail(400, "accent must be a colour like #0ea5e9")
    d.update(name=name, accent=accent)
    logo = b.get("logo")
    if logo:
        m = re.fullmatch(r"data:([\w/+.-]+);base64,([A-Za-z0-9+/=]+)", logo)
        if not m or m.group(1) not in TYPES:
            raise Fail(400, "logo must be a PNG, SVG, JPEG or WebP image")
        raw = base64.b64decode(m.group(2))
        if len(raw) > 2 * 1024 * 1024:
            raise Fail(400, "logo must be under 2 MB")
        if m.group(1) == "image/svg+xml" and re.search(rb"<script|on\w+\s*=|javascript:", raw, re.I):
            raise Fail(400, "that SVG contains scripts")
        for f in os.listdir(BRAND):
            if f.startswith("logo."):
                os.remove(os.path.join(BRAND, f))
        name_ = "logo." + TYPES[m.group(1)]
        durable.write(os.path.join(BRAND, name_), raw)
        d["logo"] = f"/static/brand/{name_}?v={len(raw)}"
    durable.write(BRAND + "/brand.json", json.dumps(d))
    return d


EXTRA_ROUTES[("GET", "/admin/brand")] = lambda c: current()
EXTRA_ROUTES[("POST", "/admin/brand")] = brand_set
