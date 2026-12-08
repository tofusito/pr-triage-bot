"""GitHub App and token authentication, with no third-party packages.

A GitHub App signs a short-lived JWT with RS256 (RSA PKCS#1 v1.5 with SHA-256)
and trades it for an installation token. The standard library has no RSA, so
this module reads the PEM private key and signs with Python's big integers.
"""
import base64
import calendar
import hashlib
import json
import threading
import time
from dataclasses import dataclass

from .github import api_call

RSA_OID = bytes.fromhex("2a864886f70d010101")
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


@dataclass(frozen=True, repr=False)
class RSAKey:
    n: int
    e: int
    p: int
    q: int
    dp: int
    dq: int
    qinv: int

    def __repr__(self) -> str:  # never print key material
        return f"RSAKey({self.n.bit_length()} bits)"


def _der(buf: bytes, i: int) -> tuple[int, bytes, int]:
    if i + 2 > len(buf):
        raise ValueError("truncated DER")
    tag, length = buf[i], buf[i + 1]
    i += 2
    if length & 0x80:
        size = length & 0x7F
        if not 1 <= size <= 4:
            raise ValueError("bad DER length")
        length = int.from_bytes(buf[i:i + size], "big")
        i += size
    if i + length > len(buf):
        raise ValueError("truncated DER")
    return tag, buf[i:i + length], i + length


def _children(buf: bytes) -> list[tuple[int, bytes]]:
    out, i = [], 0
    while i < len(buf):
        tag, value, i = _der(buf, i)
        out.append((tag, value))
    return out


def load_private_key(pem: str) -> RSAKey:
    """Read an unencrypted RSA key in PKCS#1 ("RSA PRIVATE KEY") or PKCS#8 ("PRIVATE KEY") PEM."""
    pem = pem.replace("\\n", "\n").strip()
    if "ENCRYPTED" in pem:
        raise ValueError("encrypted private keys are not supported")
    body = "".join(line.strip() for line in pem.splitlines() if line.strip() and not line.startswith("-----"))
    tag, seq, _ = _der(base64.b64decode(body, validate=True), 0)
    if tag != 0x30:
        raise ValueError("not a DER sequence")
    items = _children(seq)
    if len(items) == 3 and items[1][0] == 0x30:  # PKCS#8 wraps the PKCS#1 key
        algorithm = _children(items[1][1])
        if not algorithm or algorithm[0] != (0x06, RSA_OID):
            raise ValueError("the private key is not an RSA key")
        tag, seq, _ = _der(items[2][1], 0)
        items = _children(seq)
    ints = [int.from_bytes(value, "big") for tag, value in items if tag == 0x02]
    if len(ints) < 9 or ints[0] != 0:
        raise ValueError("not an RSA private key")
    _, n, e, _d, p, q, dp, dq, qinv = ints[:9]
    if p * q != n:
        raise ValueError("inconsistent RSA key")
    return RSAKey(n, e, p, q, dp, dq, qinv)


def rs256_sign(key: RSAKey, message: bytes) -> bytes:
    k = (key.n.bit_length() + 7) // 8
    t = SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    if k < len(t) + 11:
        raise ValueError("RSA key too small")
    m = int.from_bytes(b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t, "big")
    s1, s2 = pow(m, key.dp, key.p), pow(m, key.dq, key.q)  # CRT
    s = s2 + ((key.qinv * (s1 - s2)) % key.p) * key.q
    if pow(s, key.e, key.n) != m:
        raise ValueError("RSA signature self-check failed")
    return s.to_bytes(k, "big")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_jwt(app_id: str, key: RSAKey, now: float | None = None) -> str:
    now = int(time.time() if now is None else now)
    issuer = int(app_id) if str(app_id).isdigit() else app_id  # app ID or client ID
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": issuer}, separators=(",", ":")).encode())
    return f"{header}.{claims}.{_b64url(rs256_sign(key, f'{header}.{claims}'.encode()))}"


class AppAuth:
    """Installation tokens for a GitHub App, cached until 5 minutes before they expire."""

    def __init__(self, app_id: str, key: RSAKey, api_url: str):
        self.app_id, self.key, self.api_url = app_id, key, api_url
        self._tokens: dict[int, tuple[str, float]] = {}
        self._login: str | None = None
        self._lock = threading.Lock()

    def _as_app(self, method: str, path: str):
        return api_call(self.api_url, method, path, "Bearer " + make_jwt(self.app_id, self.key))

    def token(self, installation_id: int | None) -> str:
        if installation_id is None:
            raise ValueError("GitHub App mode needs an installation id")
        with self._lock:
            cached = self._tokens.get(installation_id)
            if cached and cached[1] - 300 > time.time():
                return cached[0]
            data = self._as_app("POST", f"/app/installations/{int(installation_id)}/access_tokens")
            expires = calendar.timegm(time.strptime(data["expires_at"], "%Y-%m-%dT%H:%M:%SZ"))
            self._tokens[installation_id] = (data["token"], expires)
            return data["token"]

    def installation_for(self, repo: str) -> int:
        return self._as_app("GET", f"/repos/{repo}/installation")["id"]

    def login(self) -> str:
        if self._login is None:
            self._login = self._as_app("GET", "/app")["slug"] + "[bot]"
        return self._login


class TokenAuth:
    """A personal or fine-grained token. Meant for local tests, not for production."""

    def __init__(self, token: str, api_url: str):
        self._token, self.api_url = token, api_url
        self._login: str | None = None

    def token(self, installation_id: int | None = None) -> str:
        return self._token

    def installation_for(self, repo: str) -> None:
        return None

    def login(self) -> str:
        if self._login is None:
            self._login = api_call(self.api_url, "GET", "/user", "Bearer " + self._token)["login"]
        return self._login
