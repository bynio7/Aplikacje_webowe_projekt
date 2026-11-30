import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE = Path(__file__).parent
DB = os.environ.get("GIELDA_DB", str(BASE / "gielda.db"))
ADMIN_LOGIN, ADMIN_PASSWORD = "admin", "smg123"  # ponytail: hardkodowane na życzenie; przed wystawieniem publicznie -> env
START_POINTS = 1000
EXTEND_WINDOW = 120  # licytacja w ostatnich 2 minutach...
EXTEND_BY = 120      # ...wydłuża aukcję o 2 minuty
MAX_INT = 10**12

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, nick TEXT NOT NULL UNIQUE COLLATE NOCASE,
    salt BLOB NOT NULL, hash BLOB NOT NULL, points INTEGER NOT NULL CHECK(points >= 0));
-- user_id NULL = sesja admina
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user_id INTEGER REFERENCES users(id));
-- owner_id NULL = trwająca aukcja; AUTOINCREMENT = id nigdy nie wraca po usunięciu
CREATE TABLE IF NOT EXISTS shares(
    id INTEGER PRIMARY KEY AUTOINCREMENT, start_price INTEGER NOT NULL, ends_at REAL NOT NULL,
    price INTEGER, leader_id INTEGER REFERENCES users(id), owner_id INTEGER REFERENCES users(id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, nick TEXT NOT NULL, text TEXT NOT NULL);
"""


@contextmanager
def db():
    """Jedna transakcja na żądanie. Przed obsługą rozlicza zakończone aukcje."""
    con = sqlite3.connect(DB, isolation_level=None, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        # ponytail: BEGIN IMMEDIATE serializuje wszystkie żądania; Postgres + blokady wierszy, gdy zabraknie
        con.execute("BEGIN IMMEDIATE")
        # ponytail: leniwe rozliczanie przy żądaniu; zadanie w tle dopiero, gdy coś ma się dziać bez ruchu
        now = time.time()
        con.execute("DELETE FROM shares WHERE owner_id IS NULL AND leader_id IS NULL AND ends_at <= ?", (now,))
        con.execute("UPDATE shares SET owner_id = leader_id WHERE owner_id IS NULL AND ends_at <= ?", (now,))
        yield con
        con.execute("COMMIT")
    finally:
        con.close()  # bez COMMIT = rollback


with sqlite3.connect(DB) as _con:
    _con.executescript(SCHEMA)

app = FastAPI(title="Giełda")


class Credentials(BaseModel):
    nick: str = Field(max_length=64)
    password: str = Field(max_length=128)


class AuctionIn(BaseModel):
    start_price: int = Field(ge=1, le=MAX_INT)
    duration_min: int = Field(ge=1, le=10080)
    quantity: int = Field(ge=1, le=100)


class BidIn(BaseModel):
    amount: int = Field(ge=1, le=MAX_INT)


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=300)


def hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def strong_password(p: str) -> bool:
    return (len(p) >= 12 and any(c.isupper() for c in p) and any(c.islower() for c in p)
            and any(c.isdigit() for c in p) and any(not c.isalnum() and not c.isspace() for c in p))


def new_session(con, user_id):
    token = secrets.token_urlsafe(32)
    # ponytail: sesje bez wygaśnięcia (kasuje je tylko wylogowanie); dodać expires_at przed produkcją
    con.execute("INSERT INTO sessions VALUES(?, ?)", (token, user_id))
    return {"token": token}


def find_session(con, authorization: str):
    token = authorization.removeprefix("Bearer ")
    return con.execute(
        "SELECT s.user_id, u.nick, u.points FROM sessions s LEFT JOIN users u ON u.id = s.user_id "
        "WHERE s.token = ?", (token,)).fetchone()


def require_session(con, authorization: str):
    s = find_session(con, authorization)
    if s is None:
        raise HTTPException(401, "Musisz się zalogować")
    return s


@app.post("/api/register", status_code=201)
def register(body: Credentials):
    if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", body.nick) or body.nick.lower() == ADMIN_LOGIN:
        raise HTTPException(400, "Nick: 3-20 znaków (litery bez polskich, cyfry, _), inny niż 'admin'")
    if not strong_password(body.password):
        raise HTTPException(400, "Hasło: min. 12 znaków, wielka i mała litera, cyfra, znak specjalny")
    salt = secrets.token_bytes(16)
    digest = hash_password(body.password, salt)  # poza transakcją, bo wolne
    with db() as con:
        try:
            cur = con.execute("INSERT INTO users(nick, salt, hash, points) VALUES(?, ?, ?, ?)",
                              (body.nick, salt, digest, START_POINTS))
        except sqlite3.IntegrityError:
            raise HTTPException(409, "Nick jest zajęty")
        return new_session(con, cur.lastrowid)


@app.post("/api/login")
def login(body: Credentials):
    # ponytail: brak limitu prób logowania; dodać przed wystawieniem publicznie
    with db() as con:
        u = con.execute("SELECT * FROM users WHERE nick = ?", (body.nick,)).fetchone()
    if u is None or not secrets.compare_digest(u["hash"], hash_password(body.password, u["salt"])):
        raise HTTPException(401, "Błędny nick lub hasło")
    with db() as con:
        return new_session(con, u["id"])


@app.post("/api/admin/login")
def admin_login(body: Credentials):
    ok_login = secrets.compare_digest(body.nick.encode(), ADMIN_LOGIN.encode())
    ok_password = secrets.compare_digest(body.password.encode(), ADMIN_PASSWORD.encode())
    if not (ok_login and ok_password):
        raise HTTPException(401, "Błędne dane administratora")
    with db() as con:
        return new_session(con, None)


@app.post("/api/logout", status_code=204)
def logout(authorization: str = Header("")):
    with db() as con:
        con.execute("DELETE FROM sessions WHERE token = ?", (authorization.removeprefix("Bearer "),))


@app.get("/api/state")
def state(authorization: str = Header("")):
    """Wszystko, czego potrzebuje UI (odpytywane co 2 s)."""
    # ponytail: polling zamiast WebSocketów (zero dodatkowych zależności)
    with db() as con:
        s = find_session(con, authorization)
        me = None
        if s and s["user_id"] is None:
            me = {"admin": True, "nick": ADMIN_LOGIN}
        elif s:
            inventory = con.execute("SELECT id, price FROM shares WHERE owner_id = ? ORDER BY id", (s["user_id"],))
            me = {"admin": False, "nick": s["nick"], "points": s["points"],
                  "inventory": [dict(r) for r in inventory]}
        auctions = con.execute(
            "SELECT a.id, a.start_price, a.ends_at, a.price, u.nick AS leader FROM shares a "
            "LEFT JOIN users u ON u.id = a.leader_id WHERE a.owner_id IS NULL ORDER BY a.id")
        messages = con.execute("SELECT * FROM (SELECT * FROM messages ORDER BY id DESC LIMIT 50) ORDER BY id")
        return {"now": time.time(), "me": me,
                "auctions": [dict(r) for r in auctions], "messages": [dict(r) for r in messages]}


@app.post("/api/admin/auctions", status_code=201)
def create_auctions(body: AuctionIn, authorization: str = Header("")):
    """Wystawia `quantity` osobnych aukcji, każda z własnym id."""
    with db() as con:
        if require_session(con, authorization)["user_id"] is not None:
            raise HTTPException(403, "Tylko dla administratora")
        ends_at = time.time() + body.duration_min * 60
        ids = [con.execute("INSERT INTO shares(start_price, ends_at) VALUES(?, ?)",
                           (body.start_price, ends_at)).lastrowid for _ in range(body.quantity)]
        return {"ids": ids}


@app.post("/api/auctions/{share_id}/bid")
def bid(share_id: int, body: BidIn, authorization: str = Header("")):
    """Punkty są blokowane przy licytacji i wracają po przebiciu, więc nie da się wydać ich dwa razy."""
    if share_id > MAX_INT:
        raise HTTPException(404, "Nie ma takiej aukcji")
    with db() as con:
        user_id = require_session(con, authorization)["user_id"]
        if user_id is None:
            raise HTTPException(403, "Admin nie licytuje")
        a = con.execute("SELECT * FROM shares WHERE id = ? AND owner_id IS NULL", (share_id,)).fetchone()
        if a is None:
            raise HTTPException(404, "Aukcja nie istnieje lub się zakończyła")
        if a["leader_id"] == user_id:
            raise HTTPException(409, "Już prowadzisz w tej aukcji")
        minimum = a["start_price"] if a["price"] is None else a["price"] + 1
        if body.amount < minimum:
            raise HTTPException(409, f"Minimalna oferta: {minimum}")
        paid = con.execute("UPDATE users SET points = points - ? WHERE id = ? AND points >= ?",
                           (body.amount, user_id, body.amount))
        if paid.rowcount == 0:
            raise HTTPException(409, "Za mało punktów")
        if a["leader_id"] is not None:
            con.execute("UPDATE users SET points = points + ? WHERE id = ?", (a["price"], a["leader_id"]))
        ends_at = a["ends_at"]
        if ends_at - time.time() < EXTEND_WINDOW:
            ends_at += EXTEND_BY
        con.execute("UPDATE shares SET price = ?, leader_id = ?, ends_at = ? WHERE id = ?",
                    (body.amount, user_id, ends_at, share_id))
        return {"ends_at": ends_at}


@app.post("/api/chat", status_code=201)
def chat(body: MessageIn, authorization: str = Header("")):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "Pusta wiadomość")
    with db() as con:
        s = require_session(con, authorization)
        con.execute("INSERT INTO messages(nick, text) VALUES(?, ?)", (s["nick"] or ADMIN_LOGIN, text))


app.mount("/", StaticFiles(directory=BASE.parent / "frontend", html=True))
