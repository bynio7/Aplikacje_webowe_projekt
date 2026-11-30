"""python test_app.py - uruchamia serwer na tymczasowej bazie i sprawdza kluczowe reguły (tylko stdlib)."""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

PORT = 8765
tmp = tempfile.TemporaryDirectory()
DB = os.path.join(tmp.name, "test.db")


def call(path, body=None, token="", method=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}{path}", data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method=method or ("GET" if body is None else "POST"))
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or "null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or "null")


def sql(query, *args):
    con = sqlite3.connect(DB)
    with con:
        con.execute(query, args)
    con.close()


def me(token):
    return call("/api/state", token=token)[1]["me"]


def auctions():
    return {a["id"]: a for a in call("/api/state")[1]["auctions"]}


server = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "main:app", "--port", str(PORT), "--log-level", "warning"],
    cwd=Path(__file__).parent, env={**os.environ, "GIELDA_DB": DB})
try:
    for _ in range(100):
        try:
            call("/api/state")
            break
        except OSError:
            time.sleep(0.1)

    password = "Tajne-Haslo-123"
    for weak in ["Kr0tkie!", "tajne-haslo-123", "TAJNE-HASLO-123", "Tajne-Haslo-abc", "TajneHaslo1234"]:
        assert call("/api/register", {"nick": "ala", "password": weak})[0] == 400, weak
    a = call("/api/register", {"nick": "ala", "password": password})[1]["token"]
    b = call("/api/register", {"nick": "bob", "password": password})[1]["token"]
    assert call("/api/register", {"nick": "ALA", "password": password})[0] == 409
    assert call("/api/register", {"nick": "Admin", "password": password})[0] == 400
    assert call("/api/login", {"nick": "ala", "password": password + "x"})[0] == 401
    assert call("/api/login", {"nick": "ala", "password": password})[0] == 200
    assert me(a) == {"admin": False, "nick": "ala", "points": 1000, "inventory": []}

    assert call("/api/admin/login", {"nick": "admin", "password": "zle"})[0] == 401
    admin = call("/api/admin/login", {"nick": "admin", "password": "smg123"})[1]["token"]
    offer = {"start_price": 100, "duration_min": 10, "quantity": 3}
    assert call("/api/admin/auctions", offer, a)[0] == 403
    assert call("/api/admin/auctions", offer)[0] == 401
    assert call("/api/admin/auctions", offer, admin)[1]["ids"] == [1, 2, 3]

    assert call("/api/auctions/1/bid", {"amount": 99}, a)[0] == 409
    assert call("/api/auctions/1/bid", {"amount": 100}, admin)[0] == 403
    before = auctions()[1]["ends_at"]
    assert call("/api/auctions/1/bid", {"amount": 100}, a)[0] == 200
    assert auctions()[1]["ends_at"] == before, "daleko od końca: bez przedłużenia"
    assert call("/api/auctions/1/bid", {"amount": 100}, b)[0] == 409
    assert call("/api/auctions/1/bid", {"amount": 200}, a)[0] == 409, "nie przebijamy siebie"
    # ala ma 900 wolnych punktów - nie wyda zablokowanych
    assert call("/api/auctions/2/bid", {"amount": 901}, a)[0] == 409

    soon = time.time() + 60
    sql("UPDATE shares SET ends_at = ? WHERE id = 1", soon)
    assert call("/api/auctions/1/bid", {"amount": 150}, b)[0] == 200
    assert abs(auctions()[1]["ends_at"] - (soon + 120)) < 0.01, "przedłużenie o 2 min"
    assert me(a)["points"] == 1000 and me(b)["points"] == 850, "zwrot dla przebitego"

    sql("UPDATE shares SET ends_at = ?", time.time() - 1)
    assert auctions() == {}
    assert me(b)["inventory"] == [{"id": 1, "price": 150}] and me(b)["points"] == 850
    assert me(a)["inventory"] == []
    assert call("/api/auctions/1/bid", {"amount": 500}, a)[0] == 404
    assert call("/api/admin/auctions", offer, admin)[1]["ids"] == [4, 5, 6], "id nie wracają"

    assert call("/api/chat", {"text": "hej"})[0] == 401
    assert call("/api/chat", {"text": "hej"}, a)[0] == 201
    assert call("/api/state")[1]["messages"][-1]["nick"] == "ala"
    assert call("/api/logout", token=a, method="POST")[0] == 204
    assert me(a) is None
    print("OK")
finally:
    server.terminate()
    server.wait()
    tmp.cleanup()
