"""Signature codec: the custom "base64" that Zhihu's VM applies to ``iv || ct``.

The encoder is *not* standard base64.  It was mapped bit-by-bit against the
live JavaScript (single-bit ciphertext probes) and is exactly:

* take ``buf = iv || ciphertext``;
* walk the bytes **backwards**, emitting each byte **LSB first**;
* cut the resulting bit stream into 6-bit groups (first bit of a group = MSB);
* ``out[p] = ALPHABET[(group_p ^ MASK[p % 16])]``.

Because ``ALPHABET`` contains ``=``, ``+`` and ``/`` as ordinary symbols, a
signature can legitimately contain ``=`` in the middle -- that is not base64
padding.

The buffer is zero-extended to a multiple of 3 bytes first (that is what the
VM does: a 32-byte payload produces 44 characters, not 43).
"""

from .tables import SIGN_ALPHABET, SIGN_MASK

_INDEX = {ch: i for i, ch in enumerate(SIGN_ALPHABET)}
assert len(_INDEX) == 64


def encode(buf):
    """Bytes -> signature body (no ``2.0_`` prefix)."""
    data = bytes(buf)
    if not data:
        return ""
    if len(data) % 3:
        data += b"\x00" * (3 - len(data) % 3)

    bits = []
    for byte in reversed(data):
        for k in range(8):
            bits.append((byte >> k) & 1)

    out = []
    for p in range(len(bits) // 6):
        v = 0
        for bit in bits[p * 6 : p * 6 + 6]:
            v = (v << 1) | bit
        out.append(SIGN_ALPHABET[v ^ SIGN_MASK[p % 16]])
    return "".join(out)


def decode(text):
    """Inverse of :func:`encode` (keeps the zero padding added by the encoder)."""
    bits = []
    for p, ch in enumerate(text):
        try:
            v = _INDEX[ch] ^ SIGN_MASK[p % 16]
        except KeyError:
            raise ValueError(f"character {ch!r} is not in the signature alphabet")
        for k in range(5, -1, -1):
            bits.append((v >> k) & 1)

    n = len(bits) // 8
    raw = bytearray(n)
    for i in range(n):
        byte = 0
        for j in range(8):
            byte |= bits[i * 8 + j] << j
        raw[n - 1 - i] = byte
    return bytes(raw)
