import base64
import hashlib
import json
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from prtriage.appauth import SHA256_DIGEST_INFO, load_private_key, make_jwt, rs256_sign


def _is_prime(n: int, rng: random.Random) -> bool:
    if n < 4:
        return n in (2, 3)
    d, r = n - 1, 0
    while d % 2 == 0:
        d, r = d // 2, r + 1
    for _ in range(20):
        x = pow(rng.randrange(2, n - 1), d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int, rng: random.Random) -> int:
    while True:
        candidate = rng.getrandbits(bits) | (3 << (bits - 2)) | 1  # top two bits set: n has exactly 2*bits bits
        if _is_prime(candidate, rng):
            return candidate


def _der_int(value: int) -> bytes:
    raw = value.to_bytes(value.bit_length() // 8 + 1, "big")
    return _der(0x02, raw)


def _der(tag: int, body: bytes) -> bytes:
    n = len(body)
    length = bytes([n]) if n < 0x80 else bytes([0x80 | ((n.bit_length() + 7) // 8)]) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + length + body


def make_pkcs1_pem(bits: int = 1024, seed: int = 7) -> tuple[str, int, int]:
    """A throwaway RSA key built in pure Python, so this test needs no tools."""
    rng = random.Random(seed)
    e = 65537
    while True:
        p, q = _prime(bits // 2, rng), _prime(bits // 2, rng)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e:
            break
    n, d = p * q, pow(e, -1, phi)
    fields = [0, n, e, d, p, q, d % (p - 1), d % (q - 1), pow(q, -1, p)]
    der = _der(0x30, b"".join(_der_int(v) for v in fields))
    body = base64.b64encode(der).decode()
    lines = [body[i:i + 64] for i in range(0, len(body), 64)]
    return "\n".join(["-----BEGIN RSA PRIVATE KEY-----", *lines, "-----END RSA PRIVATE KEY-----"]), n, e


def _b64url_decode(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


class PureRsaTest(unittest.TestCase):
    def test_signature_matches_pkcs1_v15(self):
        pem, n, e = make_pkcs1_pem()
        key = load_private_key(pem)
        signature = rs256_sign(key, b"hello")
        k = (n.bit_length() + 7) // 8
        em = pow(int.from_bytes(signature, "big"), e, n).to_bytes(k, "big")
        t = SHA256_DIGEST_INFO + hashlib.sha256(b"hello").digest()
        self.assertEqual(em, b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t)

    def test_jwt_claims_and_escaped_newlines(self):
        pem, _, _ = make_pkcs1_pem()
        key = load_private_key(pem.replace("\n", "\\n"))  # how keys often arrive in env vars
        header, claims, _sig = make_jwt("12345", key, now=1_000_000).split(".")
        self.assertEqual(json.loads(_b64url_decode(header)), {"alg": "RS256", "typ": "JWT"})
        self.assertEqual(json.loads(_b64url_decode(claims)), {"iat": 999_940, "exp": 1_000_540, "iss": 12345})

    def test_rejects_bad_keys(self):
        with self.assertRaises(ValueError):
            load_private_key("-----BEGIN ENCRYPTED PRIVATE KEY-----\nAAAA\n-----END ENCRYPTED PRIVATE KEY-----")
        with self.assertRaises(ValueError):
            load_private_key("-----BEGIN RSA PRIVATE KEY-----\nMAA=\n-----END RSA PRIVATE KEY-----")

    def test_repr_hides_key(self):
        pem, _, _ = make_pkcs1_pem()
        self.assertEqual(repr(load_private_key(pem)), "RSAKey(1024 bits)")


@unittest.skipUnless(shutil.which("openssl"), "openssl not installed")
class OpenSslCrossCheckTest(unittest.TestCase):
    """Keys made by openssl, signatures checked by openssl."""

    def _check(self, genkey_cmd):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            subprocess.run(["openssl", *genkey_cmd(str(d / "key.pem"))], check=True, capture_output=True)
            subprocess.run(["openssl", "rsa", "-in", str(d / "key.pem"), "-pubout", "-out", str(d / "pub.pem")],
                           check=True, capture_output=True)
            jwt = make_jwt("42", load_private_key((d / "key.pem").read_text()))
            header, claims, sig = jwt.split(".")
            (d / "msg").write_bytes(f"{header}.{claims}".encode())
            (d / "sig").write_bytes(_b64url_decode(sig))
            result = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(d / "pub.pem"),
                                     "-signature", str(d / "sig"), str(d / "msg")], capture_output=True, text=True)
            self.assertIn("Verified OK", result.stdout)

    def test_pkcs8_key(self):
        self._check(lambda out: ["genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", out])

    def test_pkcs1_key(self):
        self._check(lambda out: ["genrsa", "-traditional", "-out", out, "2048"])


if __name__ == "__main__":
    unittest.main()
