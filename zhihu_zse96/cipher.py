"""The modified-SM4 ("laes") block cipher used by Zhihu's ``x-zse-96`` 2.0.

Recovered from the bytecode VM inside Zhihu's web bundle::

    __g.r(e):                      # one block, 32 rounds
        n[0..3] = big_endian_words(e)
        for r in 0..31:
            n[r+4] = n[r] ^ G(n[r+1] ^ n[r+2] ^ n[r+3] ^ h.zk[r])
        return (n[35], n[34], n[33], n[32])

    __g.x(e, t):                   # CBC over whole buffer, t = chaining value
        for each 16-byte block:
            a = block ^ t
            t = __g.r(a)
            out += t

``t`` therefore plays the role of the IV: the cipher is plain CBC, only the
round function and the (fixed) key schedule differ from standard SM4.
"""

from .tables import LAES_ROUND_KEYS, LAES_SBOX

BLOCK_SIZE = 16
_M32 = 0xFFFFFFFF


def _rotl(value, bits):
    return ((value << bits) | (value >> (32 - bits))) & _M32


def _tau(x):
    """Non-linear layer ``G``: S-box substitution + linear transform."""
    v = (
        (LAES_SBOX[(x >> 24) & 0xFF] << 24)
        | (LAES_SBOX[(x >> 16) & 0xFF] << 16)
        | (LAES_SBOX[(x >> 8) & 0xFF] << 8)
        | LAES_SBOX[x & 0xFF]
    )
    return v ^ _rotl(v, 2) ^ _rotl(v, 10) ^ _rotl(v, 18) ^ _rotl(v, 24)


def _word(buf, off):
    return (
        (buf[off] << 24) | (buf[off + 1] << 16) | (buf[off + 2] << 8) | buf[off + 3]
    )


def _pack(words):
    out = bytearray()
    for w in words:
        out += bytes(((w >> 24) & 0xFF, (w >> 16) & 0xFF, (w >> 8) & 0xFF, w & 0xFF))
    return bytes(out)


def _crypt_block(block, round_keys):
    if len(block) != BLOCK_SIZE:
        raise ValueError("laes works on 16-byte blocks")
    x = [_word(block, i) for i in range(0, BLOCK_SIZE, 4)]
    for r in range(32):
        x.append(x[r] ^ _tau(x[r + 1] ^ x[r + 2] ^ x[r + 3] ^ round_keys[r]))
    return _pack((x[35], x[34], x[33], x[32]))


def encrypt_block(block):
    return _crypt_block(block, LAES_ROUND_KEYS)


def decrypt_block(block):
    return _crypt_block(block, tuple(reversed(LAES_ROUND_KEYS)))


def cbc_encrypt(data, iv):
    """``__g.x(data, iv)`` -- CBC, no padding (len(data) must be a multiple of 16)."""
    data = bytes(data)
    iv = bytes(iv)
    if len(iv) != BLOCK_SIZE:
        raise ValueError("IV must be 16 bytes")
    if not data or len(data) % BLOCK_SIZE:
        raise ValueError("data length must be a non-zero multiple of 16")
    chaining = iv
    out = bytearray()
    for off in range(0, len(data), BLOCK_SIZE):
        block = bytes(a ^ b for a, b in zip(data[off : off + BLOCK_SIZE], chaining))
        chaining = encrypt_block(block)
        out += chaining
    return bytes(out)


def cbc_decrypt(data, iv):
    """Inverse of :func:`cbc_encrypt` (used for self-checks / debugging)."""
    data = bytes(data)
    iv = bytes(iv)
    if len(iv) != BLOCK_SIZE or len(data) % BLOCK_SIZE:
        raise ValueError("data must be a multiple of 16 and IV 16 bytes")
    chaining = iv
    out = bytearray()
    for off in range(0, len(data), BLOCK_SIZE):
        block = data[off : off + BLOCK_SIZE]
        plain = decrypt_block(block)
        out += bytes(a ^ b for a, b in zip(plain, chaining))
        chaining = block
    return bytes(out)
