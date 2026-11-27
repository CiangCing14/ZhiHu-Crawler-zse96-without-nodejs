"""Regression tests against vectors captured from Zhihu's own JavaScript.

Each vector is ``(input, iv, expected signature body)``.  The IVs are fixed so
the comparison is exact -- in production the IV is random and the signature
changes on every call while staying valid.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from zhihu_zse96 import codec, signature  # noqa: E402
from zhihu_zse96.cipher import cbc_decrypt, cbc_encrypt  # noqa: E402

#: (plaintext handed to ``__g._encrypt``, iv hex, signature body captured in Chrome)
VECTORS = [
    (
        "5d41402abc4b2a76b9719d911017c592",
        "b24dc6e77f513068a279e14d1b3742ef",
        "XwuJgK6r0HNPVWSua1OxaPKtQh5O7UqKs5i5M4wfDl2opiKJyqHH0/q3F9ZyJyXu",
    ),
    (
        "8f388c56fbe809e7770fb2b82327778d",
        "6e6df0f9548404a5a115639c36fa7012",
        "3tSUY+k1hmb/UMWCdpWuoD/WHj92YtF6Mw5JrIxuS1O/eBQjan4qvrMfRkoeeya2",
    ),
    (
        "00000000000000000000000000000000",
        "8a445c9e4b53250a6e793f65e6efd4d8",
        "fB4iJ7w=jL0NCFUr/2QGm=mVrq2j1TU19hr2UT/9OKTAVg7l=9UH7fUMUwRBSFX0",
    ),
    (
        "ffffffffffffffffffffffffffffffff",
        "5eccd2761a0f10e2c760360d7fca6de5",
        "61SCKdVDfXwe/1LZnxTBt3H/Uq01nuwf64CzFZunpYbywBN=yILIOmjRYWfUkKuZ",
    ),
    # 15-char payload: single block, exercises the codec's zero extension (44 chars)
    (
        "0123456789abcde",
        "f7d5ae0c2fddf038e0c0b46453058be6",
        "+RfmbrOqwL2N+RubwKL3d8Xlc4x1XFce1mLNiZfL74iK",
    ),
]


class SignatureVectors(unittest.TestCase):
    def test_browser_vectors(self):
        for plain, iv_hex, expected in VECTORS:
            with self.subTest(plain=plain):
                got = signature.sign_digest(plain, iv=bytes.fromhex(iv_hex))
                self.assertEqual(got, signature.SIGN_PREFIX + expected)

    def test_prefix_and_length(self):
        sig = signature.x_zse_96("/api/v4/search_v3?q=1", "d_c0_fake")
        self.assertTrue(sig.startswith("2.0_"))
        self.assertEqual(len(sig), 4 + 64)

    def test_unique_iv(self):
        a = signature.x_zse_96("/api/v4/search_v3?q=1", "d_c0")
        b = signature.x_zse_96("/api/v4/search_v3?q=1", "d_c0")
        self.assertNotEqual(a, b)

    def test_roundtrip_self_check(self):
        path = "/api/v4/search_v3?q=python&limit=20"
        d_c0 = "ANCW96oK1BWPTsvJdsswa5U5WLIBChsm4js=|1667787128"
        sig = signature.x_zse_96(path, d_c0, "101_3_3.0")
        self.assertTrue(signature.verify_signature(sig, path, d_c0, "101_3_3.0"))
        self.assertFalse(signature.verify_signature(sig, path + "x", d_c0, "101_3_3.0"))
        tail, iv, ct = signature.open_signature(sig)
        self.assertEqual(len(iv), 16)
        self.assertEqual(len(ct), 32)
        self.assertEqual(tail, signature.md5_hex(
            signature.build_source(path, d_c0, "101_3_3.0"))[14:])

    def test_source_with_x_zst_81(self):
        src = signature.build_source("/x?y=1", "dc0", "101_3_3.0", "zst81")
        self.assertEqual(src, "101_3_3.0+/x?y=1+dc0+zst81")


class CipherTests(unittest.TestCase):
    def test_cbc_roundtrip(self):
        iv = bytes(range(16))
        data = bytes(range(48))
        self.assertEqual(cbc_decrypt(cbc_encrypt(data, iv), iv), data)

    def test_block_matches_live_vm(self):
        # captured from the live VM: __g.x(new Array(16).fill(0), Array(16).fill(0))
        zeros = bytes(16)
        self.assertEqual(
            cbc_encrypt(zeros, zeros).hex(),
            "a8dfd4b11fd37a1b753f554aca5b6cb7",
        )
        # __g.x([0..15], Array(16).fill(0))
        self.assertEqual(
            cbc_encrypt(bytes(range(16)), zeros).hex(),
            "08935885f62527284eab45bac5309797",
        )


class CodecTests(unittest.TestCase):
    def test_roundtrip(self):
        buf = bytes(range(48))
        text = codec.encode(buf)
        self.assertEqual(len(text), 64)
        self.assertEqual(codec.decode(text)[:48], buf)

    def test_alphabet_is_unique(self):
        self.assertEqual(len(set(codec.SIGN_ALPHABET)), 64)


class ClientSigningTests(unittest.TestCase):
    def test_signed_headers_without_network(self):
        from zhihu_zse96.client import ZhihuClient

        cli = ZhihuClient(d_c0="ANCW96oK1BWPTsvJdsswa5U5WLIBChsm4js=|1667787128")
        headers = cli.signed_headers("/api/v4/search_v3?q=x")
        self.assertEqual(headers["x-zse-93"], "101_3_3.0")
        self.assertTrue(headers["x-zse-96"].startswith("2.0_"))
        self.assertEqual(headers["x-requested-with"], "fetch")


if __name__ == "__main__":
    unittest.main(verbosity=2)
