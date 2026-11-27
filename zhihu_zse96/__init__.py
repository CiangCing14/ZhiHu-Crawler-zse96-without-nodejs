"""Pure-Python implementation of Zhihu's ``x-zse-96`` (2.0) signature.

No Node.js, no JavaScript engine, no headless browser: the obfuscated
bytecode VM that ships with Zhihu's front-end was reduced to

* a modified SM4 block cipher with a fixed key schedule (:mod:`.cipher`),
* a bit-permuted base64-like codec (:mod:`.codec`),
* the md5-salt-truncate-pad pipeline (:mod:`.signature`).

Quick start::

    from zhihu_zse96 import x_zse_96, extract_d_c0

    d_c0 = extract_d_c0(cookie_string)
    header = x_zse_96("/api/v4/search_v3?t=general&q=python", d_c0)
    # header -> "2.0_...."

Or talk to the API directly::

    from zhihu_zse96 import ZhihuClient
    api = ZhihuClient()                 # bootstraps an anonymous d_c0 cookie
    api.search("狼的孩子雨和雪", limit=20)
"""

from .codec import decode, encode
from .cipher import cbc_decrypt, cbc_encrypt, decrypt_block, encrypt_block
from .session import DEFAULT_PATH as DEFAULT_SESSION_PATH
from .session import ZhihuSession, parse_cookie_input
from .signature import (
    SIGN_PREFIX,
    build_source,
    extract_d_c0,
    md5_hex,
    open_signature,
    sign_source,
    verify_signature,
    x_zse_96,
)
from .tables import DEFAULT_ZSE93
from .transport import RequestsTransport, UrllibTransport, default_transport

__all__ = [
    "DEFAULT_SESSION_PATH",
    "DEFAULT_ZSE93",
    "RequestsTransport",
    "SIGN_PREFIX",
    "UrllibTransport",
    "ZhihuClient",
    "ZhihuError",
    "ZhihuSession",
    "SessionExpired",
    "build_source",
    "canonical_url",
    "created_ts",
    "MEMBER_KINDS",
    "summarize_member_item",
    "cbc_decrypt",
    "cbc_encrypt",
    "decode",
    "decrypt_block",
    "default_transport",
    "encode",
    "encrypt_block",
    "extract_d_c0",
    "md5_hex",
    "open_signature",
    "parse_cookie_input",
    "sign_source",
    "summarize_activity",
    "verify_signature",
    "x_zse_96",
]

__version__ = "1.1.0"


def __getattr__(name):  # lazy: the HTTP client is optional for pure signing
    if name in (
        "ZhihuClient",
        "ZhihuError",
        "SessionExpired",
        "summarize_activity",
        "summarize_member_item",
        "canonical_url",
        "created_ts",
    "MEMBER_KINDS",
    ):
        from . import client as _client

        return getattr(_client, name)
    raise AttributeError(name)
