"""Phone access: lets the Orbit Android app (or a phone browser) use this station over your Wi-Fi.

Off by default. Turning it on in Settings creates a pairing code (saved in ORBIT_HOME/phone_code)
and the launcher starts a second server on 0.0.0.0:PORT. Every request that arrives through that
second server must carry the code, either in /pair?code=... (which sets a cookie) or in the cookie.
Turning it off deletes the code, so paired phones are locked out at once.
"""
import hmac
import os
import secrets
import socket
from pathlib import Path

PORT = int(os.getenv("ORBIT_PHONE_PORT", "8765"))
COOKIE = "orbit_phone"
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I: easy to type on a phone
PC_ONLY = ("/api/phone", "/api/shutdown", "/api/open-folder")  # a phone can't manage pairing or stop the PC app


def _path(home: Path) -> Path:
    return home / "phone_code"


def normalize(code: str) -> str:
    """'abcde-fghjk' and 'ABCDEFGHJK' are the same code."""
    return "".join(c for c in (code or "").upper() if c.isalnum())


def get_code(home: Path) -> str | None:
    p = _path(home)
    return p.read_text(encoding="utf-8").strip() if p.exists() else None


def new_code(home: Path) -> str:
    code = "".join(secrets.choice(ALPHABET) for _ in range(10))  # 32^10 ≈ 10^15 guesses
    _path(home).write_text(code, encoding="utf-8")
    return code


def disable(home: Path):
    _path(home).unlink(missing_ok=True)


def matches(home: Path, supplied: str | None) -> bool:
    code = get_code(home)
    # compare_digest takes the same time whether the first or last character is wrong
    return bool(code) and hmac.compare_digest(normalize(supplied).encode(), code.encode())


def pretty(code: str) -> str:
    return f"{code[:5]}-{code[5:]}"


def lan_ip() -> str:
    """This PC's address on the local network. Connecting a UDP socket sends nothing; it only picks a route."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def mark(app):
    """Wrap the app for the phone server: requests through it are flagged so the middleware checks the code."""

    async def phone_app(scope, receive, send):
        scope["orbit_phone"] = True
        await app(scope, receive, send)

    return phone_app
