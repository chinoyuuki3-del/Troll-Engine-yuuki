"""Troll Engine Python server.

The server serves the large HTML file itself and keeps shared data in SQLite.
It is intentionally invitation-ready: public deployment should set TROLL_ADMIN_KEY
and add real account authentication before sharing beyond a small trusted group.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent
DB_PATH = ROOT / "data" / "troll_engine.db"
ADMIN_KEY = os.environ.get("TROLL_ADMIN_KEY", "")
TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def clean(value: str, maximum: int, fallback: str = "") -> str:
    value = TEXT.sub(" ", str(value or "")).strip()
    return value[:maximum] or fallback


def connection() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def initialise() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connection() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS features (
              id TEXT PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL,
              category TEXT NOT NULL, status TEXT NOT NULL, created_by TEXT NOT NULL,
              created_at TEXT NOT NULL, admin_note TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS votes (
              feature_id TEXT NOT NULL, user_id TEXT NOT NULL, created_at TEXT NOT NULL,
              PRIMARY KEY (feature_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS reviews (
              feature_id TEXT NOT NULL, user_id TEXT NOT NULL, approved INTEGER NOT NULL,
              note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
              PRIMARY KEY (feature_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS inventory (
              user_id TEXT NOT NULL, item_id TEXT NOT NULL, received_at TEXT NOT NULL,
              PRIMARY KEY (user_id, item_id)
            );
            CREATE TABLE IF NOT EXISTS gifts (
              id TEXT PRIMARY KEY, item_id TEXT NOT NULL, from_user TEXT NOT NULL,
              to_user TEXT NOT NULL, message TEXT NOT NULL, status TEXT NOT NULL,
              created_at TEXT NOT NULL
            );
            """
        )
        if not db.execute("SELECT 1 FROM features LIMIT 1").fetchone():
            seed = [
                ("feature-home", "ホーム画面を並べ替え", "タイルをドラッグして自分だけのホーム画面を作る。", "ホーム", "voting"),
                ("feature-gift", "アイテムギフト", "バッジやテーマを友だちへ安全に送る。", "ショッピング", "voting"),
                ("feature-aft", "AFT共有", "招待した友だちだけにAFTを共有できる。", "AFT", "voting"),
                ("feature-save", "クラウドセーブ", "別の端末でも設定と所持品を引き継ぐ。", "サーバー", "review"),
            ]
            db.executemany(
                "INSERT INTO features(id,title,description,category,status,created_by,created_at) VALUES(?,?,?,?,?,?,?)",
                [(item_id, title, description, category, status, "system", now()) for item_id, title, description, category, status in seed],
            )


def user_id(value: str | None) -> str:
    candidate = clean(value or "", 80)
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", candidate):
        raise HTTPException(400, "端末IDが正しくありません。")
    return candidate


def require_admin(value: str | None) -> None:
    if not ADMIN_KEY or not value or not secrets.compare_digest(value, ADMIN_KEY):
        raise HTTPException(403, "管理者権限が必要です。")


def feature_rows() -> list[dict]:
    with connection() as db:
        rows = db.execute(
            """
            SELECT f.*, COUNT(DISTINCT v.user_id) AS votes,
              SUM(CASE WHEN r.approved = 1 THEN 1 ELSE 0 END) AS approvals,
              SUM(CASE WHEN r.approved = 0 THEN 1 ELSE 0 END) AS changes_requested
            FROM features f
            LEFT JOIN votes v ON v.feature_id = f.id
            LEFT JOIN reviews r ON r.feature_id = f.id
            GROUP BY f.id ORDER BY f.created_at DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


class FeatureCreate(BaseModel):
    title: str = Field(max_length=60)
    description: str = Field(max_length=500)
    category: str = Field(default="その他", max_length=30)


class Review(BaseModel):
    approved: bool
    note: str = Field(default="", max_length=300)


class AdminDecision(BaseModel):
    status: Literal["voting", "development", "review", "admin_review", "published", "returned"]
    note: str = Field(default="", max_length=300)


class GiftCreate(BaseModel):
    item_id: str = Field(max_length=80)
    to_user: str = Field(max_length=80)
    message: str = Field(default="", max_length=180)


class Hub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()

    async def send(self, event: str) -> None:
        dead: list[WebSocket] = []
        for client in self.clients:
            try:
                await client.send_json({"type": event, "at": now()})
            except Exception:
                dead.append(client)
        for client in dead:
            self.clients.discard(client)


hub = Hub()


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialise()
    yield


app = FastAPI(title="Troll Engine Python Server", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
async def home():
    # The deployed repository keeps the original large page at this path.
    # Injecting the bridge at response time avoids maintaining a second 2.5 MB copy.
    source = ROOT / "client" / "public" / "troll-engine.html"
    if not source.exists():
        source = ROOT / "web" / "troll-engine-server.html"
    page = source.read_text(encoding="utf-8")
    page = re.sub(r'<script[^>]+peerjs[^>]*></script>', '', page, flags=re.I)
    page = page.replace("</head>", '<script defer src="/static/server-bridge.js"></script></head>', 1)
    return HTMLResponse(page)


@app.get("/api/health")
async def health():
    return {"ok": True, "service": "troll-engine-python", "time": now()}


@app.get("/api/features")
async def list_features():
    return {"items": feature_rows(), "review_rule": "確認担当3人のうち2人がOKで管理者レビューへ"}


@app.post("/api/features", status_code=201)
async def create_feature(payload: FeatureCreate, x_troll_user: str | None = Header(default=None)):
    owner = user_id(x_troll_user)
    item = {
        "id": "feature-" + secrets.token_urlsafe(8),
        "title": clean(payload.title, 60),
        "description": clean(payload.description, 500),
        "category": clean(payload.category, 30, "その他"),
    }
    if not item["title"] or not item["description"]:
        raise HTTPException(400, "タイトルと説明を入力してください。")
    with connection() as db:
        db.execute("INSERT INTO features(id,title,description,category,status,created_by,created_at) VALUES(?,?,?,?,?,?,?)", (*item.values(), "voting", owner, now()))
    await hub.send("features_changed")
    return item | {"status": "voting"}


@app.post("/api/features/{feature_id}/vote")
async def vote(feature_id: str, x_troll_user: str | None = Header(default=None)):
    owner = user_id(x_troll_user)
    with connection() as db:
        if not db.execute("SELECT 1 FROM features WHERE id=?", (feature_id,)).fetchone():
            raise HTTPException(404, "機能が見つかりません。")
        exists = db.execute("SELECT 1 FROM votes WHERE feature_id=? AND user_id=?", (feature_id, owner)).fetchone()
        if exists:
            db.execute("DELETE FROM votes WHERE feature_id=? AND user_id=?", (feature_id, owner))
            voted = False
        else:
            db.execute("INSERT INTO votes(feature_id,user_id,created_at) VALUES(?,?,?)", (feature_id, owner, now()))
            voted = True
    await hub.send("features_changed")
    return {"voted": voted}


@app.post("/api/features/{feature_id}/review")
async def review(feature_id: str, payload: Review, x_troll_user: str | None = Header(default=None)):
    owner = user_id(x_troll_user)
    with connection() as db:
        feature = db.execute("SELECT created_by FROM features WHERE id=?", (feature_id,)).fetchone()
        if not feature:
            raise HTTPException(404, "機能が見つかりません。")
        if feature["created_by"] == owner:
            raise HTTPException(403, "作成者本人は確認担当になれません。")
        db.execute("INSERT OR REPLACE INTO reviews(feature_id,user_id,approved,note,created_at) VALUES(?,?,?,?,?)", (feature_id, owner, int(payload.approved), clean(payload.note, 300), now()))
    await hub.send("features_changed")
    return {"ok": True}


@app.post("/api/features/{feature_id}/admin")
async def decide(feature_id: str, payload: AdminDecision, x_admin_key: str | None = Header(default=None)):
    require_admin(x_admin_key)
    with connection() as db:
        if not db.execute("SELECT 1 FROM features WHERE id=?", (feature_id,)).fetchone():
            raise HTTPException(404, "機能が見つかりません。")
        db.execute("UPDATE features SET status=?,admin_note=? WHERE id=?", (payload.status, clean(payload.note, 300), feature_id))
    await hub.send("features_changed")
    return {"ok": True, "status": payload.status}


@app.get("/api/shop/catalog")
async def catalog():
    return {"items": [
        {"id": "badge-founder", "name": "はじまりバッジ", "kind": "badge", "points": 30},
        {"id": "theme-neon", "name": "ネオンテーマ", "kind": "theme", "points": 120},
        {"id": "frame-cloud", "name": "クラウドフレーム", "kind": "frame", "points": 70},
    ]}


@app.post("/api/gifts", status_code=201)
async def create_gift(payload: GiftCreate, x_troll_user: str | None = Header(default=None)):
    sender = user_id(x_troll_user)
    recipient = user_id(payload.to_user)
    if sender == recipient:
        raise HTTPException(400, "自分自身にはギフトできません。")
    gift = {"id": "gift-" + secrets.token_urlsafe(8), "item_id": clean(payload.item_id, 80), "from_user": sender, "to_user": recipient, "message": clean(payload.message, 180)}
    with connection() as db:
        db.execute("INSERT INTO gifts(id,item_id,from_user,to_user,message,status,created_at) VALUES(?,?,?,?,?,'pending',?)", (*gift.values(), now()))
    await hub.send("gifts_changed")
    return gift | {"status": "pending"}


@app.post("/api/gifts/{gift_id}/accept")
async def accept_gift(gift_id: str, x_troll_user: str | None = Header(default=None)):
    recipient = user_id(x_troll_user)
    with connection() as db:
        gift = db.execute("SELECT * FROM gifts WHERE id=? AND to_user=?", (gift_id, recipient)).fetchone()
        if not gift or gift["status"] != "pending":
            raise HTTPException(404, "受け取れるギフトがありません。")
        db.execute("UPDATE gifts SET status='accepted' WHERE id=?", (gift_id,))
        db.execute("INSERT OR IGNORE INTO inventory(user_id,item_id,received_at) VALUES(?,?,?)", (recipient, gift["item_id"], now()))
    await hub.send("gifts_changed")
    return {"ok": True, "item_id": gift["item_id"]}


@app.websocket("/ws")
async def socket(websocket: WebSocket):
    await websocket.accept()
    hub.clients.add(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.clients.discard(websocket)
