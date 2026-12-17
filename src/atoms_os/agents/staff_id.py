"""Staff numbers: 8 digits, unique by construction, random-looking, with a check digit that catches typos.

    staff number = 7 digits P_k(n)  +  1 Damm check digit
    n            = hiring sequence number (0 for the first member, 1 for the next, ...)
    P_k          = a keyed permutation of {0, ..., 9 999 999}

Why this and not "draw a random number and check for collisions":

1. P_k is a balanced Feistel network on 24-bit numbers (two 12-bit halves, 8 rounds, round function = SHA-256 of key,
   round and right half). Any Feistel network is a bijection, whatever its round function, because each round
   (L, R) -> (R, L xor F(R)) is undone by (L, R) = (R' xor F(L'), L') (Luby and Rackoff 1988 studied when it is also
   pseudorandom). Restricting it to the domain 0..9 999 999 by cycle walking (apply it again until the result falls
   inside the domain) keeps it a bijection on that domain (Black and Rogaway 2002, "Ciphers with arbitrary finite
   domains"). So two hires can never get the same number, there is nothing to check, and without the key the numbers
   do not reveal the order of hiring.
2. The check digit is H. Michael Damm's (2004): a weakly totally anti-symmetric quasigroup of order 10. It detects
   every single-digit error and every swap of two adjacent digits. The tests check both properties of the table
   below by brute force.

The key: :func:`key_from_env` reads ``ATOMS_STAFF_ID_KEY`` (any text), else :func:`load_key` draws 32 bytes once from
the operating system's random source and keeps them in a file (default ``.atoms/id_key``). Keep that file out of
version control. Examples and tests pass an explicit demo key.
"""
from __future__ import annotations

import hashlib
import os
import secrets
from pathlib import Path

ENV_KEY = "ATOMS_STAFF_ID_KEY"

# Damm (2004) operation table: row = interim digit, column = next digit.
DAMM = (
    (0, 3, 1, 7, 5, 9, 8, 6, 4, 2),
    (7, 0, 9, 2, 1, 5, 4, 8, 6, 3),
    (4, 2, 0, 6, 8, 7, 1, 3, 5, 9),
    (1, 7, 5, 0, 9, 8, 3, 4, 2, 6),
    (6, 1, 2, 3, 0, 4, 5, 9, 7, 8),
    (3, 6, 7, 4, 2, 0, 9, 5, 8, 1),
    (5, 8, 6, 9, 7, 2, 0, 1, 3, 4),
    (8, 9, 4, 5, 3, 6, 2, 0, 1, 7),
    (9, 4, 3, 8, 6, 1, 7, 2, 0, 5),
    (2, 5, 8, 1, 4, 3, 6, 7, 9, 0),
)
DOMAIN = 10 ** 7  # seven digits before the check digit
HALF_BITS = 12  # 24-bit Feistel: 2^24 = 16 777 216 >= 10^7, so cycle walking needs under 2 tries on average
ROUNDS = 8


def damm(digits: str) -> int:
    """Check digit of a string of digits."""
    interim = 0
    for ch in digits:
        interim = DAMM[interim][int(ch)]
    return interim


def damm_valid(number) -> bool:
    """True when the last digit is the Damm check digit of the others."""
    s = str(number).replace("-", "").replace(" ", "")
    return s.isdigit() and damm(s) == 0


def _round(key: bytes, r: int, half: int) -> int:
    h = hashlib.sha256(key + bytes([r]) + half.to_bytes(2, "big")).digest()
    return int.from_bytes(h[:2], "big") & ((1 << HALF_BITS) - 1)


def feistel(x: int, key: bytes, half_bits: int = HALF_BITS, rounds: int = ROUNDS) -> int:
    """A bijection on [0, 2^(2*half_bits))."""
    mask = (1 << half_bits) - 1
    left, right = x >> half_bits, x & mask
    for r in range(rounds):
        left, right = right, left ^ (_round(key, r, right) & mask)
    return (left << half_bits) | right


def permute(n: int, key: bytes, domain: int = DOMAIN, half_bits: int = HALF_BITS) -> int:
    """A bijection on [0, domain): Feistel plus cycle walking."""
    if not 0 <= n < domain:
        raise ValueError(f"sequence number {n} outside 0..{domain - 1}")
    x = feistel(n, key, half_bits)
    while x >= domain:
        x = feistel(x, key, half_bits)
    return x


def staff_number(seq: int, key: bytes) -> str:
    body = f"{permute(seq, key):07d}"
    return body + str(damm(body))


def pretty(number) -> str:
    """'48291735' -> '4829-1735' (for people to read; the digits are the id)."""
    s = str(number)
    return s[:4] + "-" + s[4:] if len(s) == 8 else s


def load_key(path) -> bytes:
    """The permutation key kept in a file: drawn once from the OS random source, then reused."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(secrets.token_bytes(32))
    return path.read_bytes()


def key_from_env(path=None) -> bytes:
    """``ATOMS_STAFF_ID_KEY`` if set, else the key file at ``path`` (default ``.atoms/id_key``), created on first use."""
    text = os.environ.get(ENV_KEY)
    if text:
        return text.encode("utf-8")
    return load_key(path or Path.cwd() / ".atoms" / "id_key")
