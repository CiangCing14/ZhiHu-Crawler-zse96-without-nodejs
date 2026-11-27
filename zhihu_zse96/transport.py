"""HTTP transport layer: one tiny interface, two backends.

``requests`` is used when installed (connection pooling, keep-alive), otherwise
the stdlib ``urllib`` backend keeps the package dependency-free.  Cookies are
*not* handled here -- the caller owns :class:`~zhihu_zse96.session.ZhihuSession`
and passes them explicitly, which keeps behaviour identical across backends and
makes the client trivially testable with a fake transport.
"""

import gzip
import json
import urllib.error
import urllib.request
import zlib

try:
    import requests
except Exception:  # pragma: no cover
    requests = None


class Response:
    __slots__ = ("status", "headers", "text", "url", "set_cookies")

    def __init__(self, status, headers, text, url="", set_cookies=None):
        self.status = int(status)
        self.headers = headers or {}
        self.text = text or ""
        self.url = url
        self.set_cookies = list(set_cookies or [])

    def header(self, name, default=""):
        lowered = name.lower()
        for key, value in self.headers.items():
            if key.lower() == lowered:
                return value
        return default

    def json(self):
        return json.loads(self.text)

    def __repr__(self):
        return f"<Response {self.status} {self.url[:60]} {len(self.text)}B>"


#: Brotli decoding blows up on some large responses (urllib3/brotli
#: "can_accept_more_data() is False"), and we never need it -- so never ask for it.
ACCEPT_ENCODING = "gzip, deflate"


def _has_header(headers, name):
    return any(key.lower() == name for key in (headers or {}))


def _is_decode_error(exc):
    """True for "server sent brotli/zstd and the decoder choked" style failures."""
    if requests is not None:
        errors = requests.exceptions
        if isinstance(exc, errors.ContentDecodingError):
            return True
        if isinstance(exc, errors.RequestException) and "decod" in str(exc).lower():
            return True
    text = str(exc).lower()
    return "content-encoding" in text or "brotli" in text or "decod" in text


class Transport:
    name = "base"

    def request(self, method, url, headers=None, timeout=15):
        raise NotImplementedError


class RequestsTransport(Transport):
    name = "requests"

    def __init__(self):
        if requests is None:  # pragma: no cover - guarded by factory
            raise RuntimeError("requests is not installed")
        self.session = requests.Session()
        self.session.headers["Accept-Encoding"] = ACCEPT_ENCODING

    def request(self, method, url, headers=None, timeout=15):
        headers = dict(headers or {})
        if not _has_header(headers, "accept-encoding"):
            headers["Accept-Encoding"] = ACCEPT_ENCODING
        try:
            resp = self.session.request(method, url, headers=headers, timeout=timeout)
            text = resp.text
        except Exception as exc:  # decoding happens lazily, at ``.text``
            if not _is_decode_error(exc):
                raise
            # ask for an uncompressed body and try once more
            headers["Accept-Encoding"] = "identity"
            resp = self.session.request(method, url, headers=headers, timeout=timeout)
            text = resp.text
        set_cookies = [f"{c.name}={c.value}" for c in resp.cookies]
        return Response(resp.status_code, dict(resp.headers), text, resp.url, set_cookies)


class UrllibTransport(Transport):
    name = "urllib"

    def request(self, method, url, headers=None, timeout=15):
        data = None
        req = urllib.request.Request(url, data=data, method=method.upper())
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        if not any(k.lower() == "accept-encoding" for k in (headers or {})):
            req.add_header("Accept-Encoding", "gzip, deflate")
        try:
            raw = urllib.request.urlopen(req, timeout=timeout)
            status, msg, body, final = raw.status, raw.headers, raw.read(), raw.geturl()
        except urllib.error.HTTPError as exc:
            status, msg, body, final = exc.code, exc.headers, exc.read(), url
        except urllib.error.URLError as exc:  # pragma: no cover - network dependent
            raise OSError(f"request failed: {exc.reason}") from exc

        encoding = (msg.get("Content-Encoding") or "").lower()
        if encoding in ("br", "zstd"):  # not decodable here -> ask for identity
            req = urllib.request.Request(url, method=method.upper())
            for key, value in (headers or {}).items():
                req.add_header(key, value)
            req.add_header("Accept-Encoding", "identity")
            try:
                raw = urllib.request.urlopen(req, timeout=timeout)
                status, msg, body, final = raw.status, raw.headers, raw.read(), raw.geturl()
            except urllib.error.HTTPError as exc:
                status, msg, body, final = exc.code, exc.headers, exc.read(), url
            encoding = (msg.get("Content-Encoding") or "").lower()
        if encoding == "gzip":
            body = gzip.decompress(body)
        elif encoding == "deflate":
            try:
                body = zlib.decompress(body)
            except zlib.error:
                body = zlib.decompress(body, -zlib.MAX_WBITS)
        text = body.decode(msg.get_content_charset() or "utf-8", "replace")
        return Response(
            status, dict(msg.items()), text, final, msg.get_all("Set-Cookie") or []
        )


def default_transport(prefer_requests=True):
    """Return a working transport (requests when available)."""
    if prefer_requests and requests is not None:
        return RequestsTransport()
    return UrllibTransport()
