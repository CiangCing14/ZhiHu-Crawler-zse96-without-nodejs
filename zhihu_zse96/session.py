r"""Persistent login state for Zhihu: cookie parsing, storage, validation, refresh.

Zhihu's web login *is* the cookie (\`\`z_c0\`\` is the session ticket, \`\`d_c0\`\` the
device id that participates in the \`\`x-zse-96\`\` signature).  There is no
username/password endpoint worth automating, so "login" here means:

* import a cookie string copied from a logged-in browser
  (\`\`login_with_cookie\`\`), or a JSON export from an extension;
* keep it in a 0600 file under \`\`~/.config/zhihu_zse96/session.json\`\`;
* reload it on the next run, refresh rotated cookies, and report when it dies.

The class is deliberately transport-agnostic: it only knows about dictionaries
of cookies and their metadata.
"""

import json
import os
import re
import time
from typing import Dict, Iterable, Optional

DEFAULT_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "zhihu_zse96"
)
DEFAULT_PATH = os.path.join(DEFAULT_DIR, "session.json")

#: Cookies without which signed requests are pointless.
REQUIRED_FOR_API = ("d_c0",)

#: The login ticket itself.
LOGIN_COOKIE = "z_c0"

#: Attributes that appear in a ``Set-Cookie`` line but are not cookies.
_COOKIE_ATTRS = {
    "path",
    "domain",
    "expires",
    "max-age",
    "secure",
    "httponly",
    "samesite",
    "priority",
    "partitioned",
}


def parse_cookie_string(raw: str) -> Dict[str, str]:
    """Parse ``"a=1; b=2"`` (browser header) into ``{"a": "1", "b": "2"}``.

    Also tolerates the ``Set-Cookie`` shape and values containing ``=``.
    """
    cookies: Dict[str, str] = {}
    if not raw:
        return cookies
    for chunk in re.split(r";\s*|\r?\n", raw.strip()):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        name = name.strip()
        if not name or name.lower() in _COOKIE_ATTRS:
            continue
        cookies[name] = value.strip().strip('"')
    return cookies


def parse_cookie_input(value: str) -> Dict[str, str]:
    """Parse a cookie string *or* a path to a cookie file (txt/json)."""
    if not value:
        return {}
    candidate = value.strip()
    if os.path.exists(candidate) and os.path.isfile(candidate):
        with open(candidate, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        stripped = text.lstrip()
        if stripped.startswith(("{", "[")):
            return parse_cookie_json(json.loads(text))
        return parse_cookie_string(text)
    return parse_cookie_string(value)


def parse_cookie_json(payload) -> Dict[str, str]:
    """Accept ``[{name,value}, ...]``, ``{name: value}`` or ``{"cookies": [...]}``."""
    if isinstance(payload, dict):
        payload = payload.get("cookies", payload)
        if isinstance(payload, dict):
            return {str(k): str(v) for k, v in payload.items()}
    out: Dict[str, str] = {}
    if isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict) and "name" in item and "value" in item:
                out[str(item["name"])] = str(item["value"])
    return out


class ZhihuSession:
    """Cookie jar + light metadata, serialisable to a JSON file."""

    def __init__(self, cookies: Optional[Dict[str, str]] = None, **meta):
        self.cookies: Dict[str, str] = dict(cookies or {})
        self.meta = dict(meta)
        self.created_at = self.meta.pop("created_at", int(time.time()))
        self.updated_at = self.meta.pop("updated_at", self.created_at)

    # ------------------------------------------------------------------ cookies
    @property
    def d_c0(self) -> str:
        return self.cookies.get("d_c0", "")

    @property
    def z_c0(self) -> str:
        return self.cookies.get(LOGIN_COOKIE, "")

    @property
    def logged_in(self) -> bool:
        return bool(self.z_c0)

    def cookie_header(self, extra: Optional[Dict[str, str]] = None) -> str:
        merged = dict(self.cookies)
        merged.update(extra or {})
        return "; ".join(f"{k}={v}" for k, v in merged.items() if v)

    def update(self, cookies: Iterable) -> bool:
        """Merge cookies; accept ``(name, value)`` pairs or a dict. Returns True if changed."""
        changed = False
        items = cookies.items() if isinstance(cookies, dict) else cookies
        for name, value in items:
            if not name or value is None:
                continue
            name, value = str(name), str(value)
            if name.lower() in _COOKIE_ATTRS:
                continue
            if value == "":
                continue
            if self.cookies.get(name) != value:
                self.cookies[name] = value
                changed = True
        if changed:
            self.updated_at = int(time.time())
        return changed

    def merge_set_cookie(self, set_cookie_headers) -> bool:
        """Apply ``Set-Cookie`` header(s); Zhihu rotates ``d_c0`` this way."""
        if isinstance(set_cookie_headers, str):
            set_cookie_headers = [set_cookie_headers] if set_cookie_headers else []
        changed = False
        for line in set_cookie_headers or []:
            first = line.split(";", 1)[0]
            changed |= self.update(parse_cookie_string(first))
        return changed

    # --------------------------------------------------------------------- meta
    def touch(self):
        self.updated_at = int(time.time())

    def age(self) -> int:
        return max(0, int(time.time()) - self.created_at)

    def describe(self) -> str:
        who = self.meta.get("name") or self.meta.get("url_token") or "?"
        return (
            f"user={who} logged_in={self.logged_in} "
            f"cookies={len(self.cookies)} age={self.age()}s"
        )

    # -------------------------------------------------------------- persistence
    def to_dict(self) -> dict:
        return {
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "meta": self.meta,
            "cookies": self.cookies,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> "ZhihuSession":
        return cls(
            cookies=payload.get("cookies") or {},
            created_at=payload.get("created_at", int(time.time())),
            updated_at=payload.get("updated_at", int(time.time())),
            **(payload.get("meta") or {}),
        )

    def save(self, path: str = DEFAULT_PATH) -> str:
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        return path

    @classmethod
    def load(cls, path: str = DEFAULT_PATH) -> Optional["ZhihuSession"]:
        if not path or not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return cls.from_dict(json.load(fh))
        except (OSError, ValueError):
            return None

    @classmethod
    def from_cookie_input(cls, value: str, **meta) -> "ZhihuSession":
        return cls(cookies=parse_cookie_input(value), **meta)
