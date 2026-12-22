"""The EVE-compatible API (EVE removal, contract C7): `/api/...` as scripts written for EVE-NG call it, answered by
twinax's own code over its own stores. `handle(Request, Backend) -> Response` is the whole door; `call` is the same
door for twinax's own modules (what `core.eve(path, cookie, method, body)` asked the old platform over HTTP)."""
import json, urllib.parse

from .api import Request, Response, handle
from .backend import Backend, Store

_default = []


def default():
    """The service's one backend (made at first use)."""
    if not _default:
        _default.append(Backend())
    return _default[0]


def call(path, cookie, method="GET", body=None, be=None, host="127.0.0.1", client="127.0.0.1"):
    """One API call made from inside twinax as the cookie's account -> the answer as a dict, shaped as before: the
    JSON object, or {"code", "status": "fail", "message"} for an answer that is not one."""
    raw = json.dumps(body).encode() if body is not None else b""
    path = urllib.parse.quote(str(path))       # a name is a name: "%41" and "?" in it are letters, as the old HTTP call sent them
    r = handle(Request(method, path, headers={"cookie": cookie or "", "content-type": "application/json", "host": host},
                       body=raw, client=client), be or default())
    try:
        out = json.loads(r.body or b"{}")
    except ValueError:
        out = None
    return out if isinstance(out, dict) else {"code": r.status, "status": "fail" if r.status >= 400 else "success", "message": "", "data": out}
