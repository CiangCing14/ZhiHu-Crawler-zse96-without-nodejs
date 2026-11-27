"""Generation of Zhihu's ``x-zse-96`` (version 2.0) request signature.

Pipeline (reverse-engineered from ``f(r).encrypt(f()(s))`` in the article's
bundle, then verified byte-for-byte against the live JavaScript):

1. ``s = x-zse-93 + "+" + path?query + "+" + d_c0``  (``+x-zst-81`` if given)
2. ``m = md5(s)`` -> 32 lowercase hex characters
3. the VM only encrypts ``m[14:]`` (18 chars for a normal md5), PKCS#7 padded
   to a 16-byte boundary with the pad byte ``16 - len % 16``
4. ``ct = laes_cbc_encrypt(plaintext, iv)`` with a fresh random 16-byte ``iv``
5. ``signature = "2.0_" + codec.encode(iv || ct)``

``x-zse-93`` is the version header (``101_3_3.0`` for the web API) and
``d_c0`` is read straight out of the cookie jar.  ``x-zst-81`` is optional:
the API accepts requests that carry ``x-zse-96`` without it, but if you have
one it must be folded into the signed string exactly as the browser does.
"""

import hashlib
import os
import re

from . import codec
from .cipher import BLOCK_SIZE, cbc_decrypt, cbc_encrypt
from .tables import DEFAULT_ZSE93

SIGN_PREFIX = "2.0_"

#: The VM drops the first 14 characters of the md5 digest before encrypting.
PLAINTEXT_OFFSET = 14

_D_C0 = re.compile(r"(?:^|;\s*)d_c0=([^;]+)")


def extract_d_c0(cookie):
    """Pull ``d_c0`` out of a raw ``Cookie:`` header / jar string."""
    if not cookie:
        return ""
    match = _D_C0.search(cookie)
    return match.group(1) if match else ""


def build_source(path, d_c0, zse93=DEFAULT_ZSE93, x_zst_81=""):
    """The string that both md5 and the cipher ultimately protect."""
    parts = [zse93, path, d_c0]
    if x_zst_81:
        parts.append(x_zst_81)
    return "+".join(parts)


def pkcs7_pad(data, block=BLOCK_SIZE):
    pad = block - (len(data) % block)
    return bytes(data) + bytes([pad]) * pad


def pkcs7_unpad(data, block=BLOCK_SIZE):
    if not data or len(data) % block:
        raise ValueError("padded data must be a multiple of the block size")
    pad = data[-1]
    if not 1 <= pad <= block:
        raise ValueError("bad PKCS#7 padding")
    return data[:-pad]


def md5_hex(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def sign_source(source, iv=None):
    """Sign an already concatenated ``s`` string.  Returns the full header value."""
    digest = md5_hex(source)
    return sign_digest(digest, iv=iv)


def sign_digest(digest, iv=None):
    """Sign a 32-char md5 hex digest (steps 3-5 above)."""
    body = digest[PLAINTEXT_OFFSET:]
    if not body:
        raise ValueError("digest is too short for the 14-character offset")
    plaintext = pkcs7_pad(body.encode("latin-1"))
    if iv is None:
        iv = os.urandom(BLOCK_SIZE)
    iv = bytes(iv)
    if len(iv) != BLOCK_SIZE:
        raise ValueError("iv must be 16 bytes")
    ciphertext = cbc_encrypt(plaintext, iv)
    return SIGN_PREFIX + codec.encode(iv + ciphertext)


def x_zse_96(path, d_c0, zse93=DEFAULT_ZSE93, x_zst_81="", iv=None):
    """Convenience wrapper: path (+query) and d_c0 in, header value out."""
    return sign_source(build_source(path, d_c0, zse93, x_zst_81), iv=iv)


def open_signature(signature):
    """Inverse of :func:`sign_digest` -- returns ``(digest_tail, iv, ciphertext)``.

    Only useful for debugging/self-checks; the server-side algorithm obviously
    also knows how to do this.
    """
    if signature.startswith(SIGN_PREFIX):
        signature = signature[len(SIGN_PREFIX) :]
    buf = codec.decode(signature)
    if len(buf) < 2 * BLOCK_SIZE:
        raise ValueError("signature payload is too short")
    iv, ciphertext = buf[:BLOCK_SIZE], buf[BLOCK_SIZE:]
    plaintext = pkcs7_unpad(cbc_decrypt(ciphertext, iv))
    return plaintext.decode("latin-1"), iv, ciphertext


def verify_signature(signature, path, d_c0, zse93=DEFAULT_ZSE93, x_zst_81=""):
    """True when ``signature`` was produced from ``path``/``d_c0`` (self-test)."""
    try:
        tail, _, _ = open_signature(signature)
    except Exception:
        return False
    return tail == md5_hex(build_source(path, d_c0, zse93, x_zst_81))[PLAINTEXT_OFFSET:]
