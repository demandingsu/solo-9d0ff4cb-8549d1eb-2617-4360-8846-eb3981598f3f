"""SQLite 存取：核对单、袋子初始数据、倒袋记录、补记记录。"""
import os
import sqlite3

from flask import g

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS bags (
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    bag_no INTEGER NOT NULL,
    init_total INTEGER NOT NULL CHECK (init_total >= 0),
    init_wrong INTEGER NOT NULL CHECK (init_wrong >= 0),
    PRIMARY KEY (case_id, bag_no)
);
CREATE TABLE IF NOT EXISTS ops (
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    src INTEGER NOT NULL,
    dst INTEGER NOT NULL,
    amount INTEGER NOT NULL CHECK (amount >= 1),
    PRIMARY KEY (case_id, seq)
);
CREATE TABLE IF NOT EXISTS measurements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
    after_step INTEGER NOT NULL CHECK (after_step >= 0),
    bag_no INTEGER NOT NULL,
    wrong INTEGER NOT NULL CHECK (wrong >= 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""


def db_path():
    return os.environ.get(
        "DATABASE_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "app.db")
    )


def get_db():
    if "db" not in g:
        path = db_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    path = db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    # 旧库升级：拆单需要修订号来发现页面停留期间的改动。
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(cases)")}
    if "revision" not in cols:
        conn.execute(
            "ALTER TABLE cases ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"
        )
    conn.commit()
    conn.close()


def get_revision(db, case_id):
    row = db.execute("SELECT revision FROM cases WHERE id=?", (case_id,)).fetchone()
    return None if row is None else int(row["revision"])


def bump_revision(db, case_id):
    """核对单每次实际改动都递增修订号；拆单提交时据此发现过期提交。"""
    db.execute("UPDATE cases SET revision = revision + 1 WHERE id=?", (case_id,))
