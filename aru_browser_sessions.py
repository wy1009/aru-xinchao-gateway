"""Persistent browser sessions shared by the two Aru-authenticated web pages."""
import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

NAME = "__Secure-aru_web"
LIFETIME = 30 * 86400
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def _fingerprint(token, password_digest):
    # A password change invalidates existing tokens without storing a password verifier here.
    return hashlib.sha256(f"{password_digest}:{token}".encode("ascii")).hexdigest()


def remaining(directory, token, password_digest):
    if not token or not TOKEN.fullmatch(token):
        return 0
    file = Path(directory) / "browser-sessions.sqlite"
    if not file.is_file():
        return 0
    with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        row = db.execute("SELECT expires FROM sessions WHERE id=?", (_fingerprint(token, password_digest),)).fetchone()
    return max(0, row[0] - int(time.time())) if row else 0


def cookie(token, prefix, seconds):
    return f"{NAME}={token}; Path={prefix}; Max-Age={seconds}; Secure; HttpOnly; SameSite=Lax"


def issue(directory, password_digest, portal_path, extra_paths=()):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(sqlite3.connect(Path(directory) / "browser-sessions.sqlite", timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, expires INTEGER NOT NULL)")
        db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        db.execute("INSERT INTO sessions VALUES (?, ?)", (_fingerprint(token, password_digest), now + LIFETIME))
    return [cookie(token, prefix, LIFETIME) for prefix in (portal_path, "/__serein", *extra_paths)]
