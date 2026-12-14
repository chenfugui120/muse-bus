#!/usr/bin/env python3
"""A lightweight HTTP task bus backed by SQLite.

The service exposes authenticated task creation, claiming, delivery, and review
endpoints using only the Python standard library.
"""
import hmac
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_TEXT = 200 * 1024
DB_PATH = os.environ.get("MUSE_BUS_DB", "/var/lib/muse-bus/tasks.sqlite3")
WRITE_LOCK = threading.Lock()


def token_value():
    value = os.environ.get("MUSE_BUS_TOKEN")
    if value:
        return value.strip()
    try:
        return Path("/etc/muse-bus/token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def connect():
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=10000")
    return db


# PATCH(L-3): sqlite3 connections used as context managers only commit/rollback;
# they are never closed. Close them explicitly instead of relying on the
# reference counter reclaiming them at request end.
@contextmanager
def db_conn():
    db = connect()
    try:
        with db:
            yield db
    finally:
        db.close()


def init_db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with db_conn() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            worker TEXT NOT NULL,
            priority INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at REAL NOT NULL,
            claimed_at REAL,
            delivered_at REAL,
            result TEXT,
            review_note TEXT,
            files TEXT NOT NULL DEFAULT '[]'
        )""")
        cols = {r[1] for r in db.execute("PRAGMA table_info(tasks)")}
        if "files" not in cols:
            db.execute("ALTER TABLE tasks ADD COLUMN files TEXT NOT NULL DEFAULT '[]'")


class Handler(BaseHTTPRequestHandler):
    # PATCH(L-7): do not advertise the implementation version in the Server header.
    server_version = "muse-bus"
    # PATCH(M-1): per-connection socket timeout (MUSE_BUS_TIMEOUT, default 30s)
    # so half-open or slow requests cannot hold a worker thread forever.
    timeout = float(os.environ.get("MUSE_BUS_TIMEOUT", "30"))

    def log_message(self, fmt, *args):
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def send_json(self, code, data):
        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def fail(self, code, message):
        self.send_json(code, {"error": message})

    def authorized(self):
        expected = token_value()
        supplied = self.headers.get("Authorization", "")
        # PATCH(L-5): the auth-scheme is case-insensitive per RFC 7235; accept
        # "bearer"/"BEARER" as well as "Bearer".
        candidate = supplied[7:] if supplied[:7].lower() == "bearer " else ""
        return bool(expected) and hmac.compare_digest(candidate.encode(), expected.encode())

    def body_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("invalid Content-Length")
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > MAX_TEXT + 8192:
            raise OverflowError("request body too large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except RecursionError as e:
            # PATCH(L-2): deeply nested JSON raises RecursionError, which used
            # to escape do_POST and kill the connection without any response.
            raise ValueError("request body nesting too deep") from e
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("request body must be JSON")
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_GET(self):
        path = urlsplit(self.path)
        if path.path == "/health":
            self.send_json(200, {"ok": True})
            return
        if not self.authorized():
            self.fail(401, "unauthorized")
            return
        if path.path == "/status":
            with db_conn() as db:
                counts = {r["status"]: r["n"] for r in db.execute("SELECT status, COUNT(*) n FROM tasks GROUP BY status")}
            self.send_json(200, {k: counts.get(k, 0) for k in ("pending", "claimed", "delivered", "reviewed", "returned")})
            return
        if path.path == "/tasks/next":
            worker = parse_qs(path.query).get("worker", [""])[0]
            if not worker:
                self.fail(400, "worker is required")
                return
            with db_conn() as db:
                row = db.execute("SELECT * FROM tasks WHERE worker=? AND status='pending' ORDER BY id ASC LIMIT 1", (worker,)).fetchone()
            if row is None:
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_json(200, self.task_dict(row))
            return
        if path.path.startswith("/tasks/"):
            task_id = path.path.removeprefix("/tasks/")
            # PATCH(L-1): str.isdigit() accepts non-ASCII digits (e.g. U+00B2
            # "²") that int() then rejects with an uncaught ValueError in
            # do_GET, killing the connection without a response.
            if not (task_id.isascii() and task_id.isdigit()):
                self.fail(404, "not found")
                return
            with db_conn() as db:
                row = db.execute("SELECT * FROM tasks WHERE id=?", (int(task_id),)).fetchone()
            if row is None:
                self.fail(404, "task not found")
            else:
                self.send_json(200, self.task_dict(row))
            return
        self.fail(404, "not found")

    @staticmethod
    def task_dict(row):
        result = dict(row)
        result["files"] = json.loads(result.pop("files", "[]"))
        return result

    def do_POST(self):
        if not self.authorized():
            self.fail(401, "unauthorized")
            return
        try:
            data = self.body_json()
            path = urlsplit(self.path).path
            if path == "/tasks":
                self.create_task(data)
                return
            parts = path.strip("/").split("/")
            # PATCH(L-1): same isascii() guard as in do_GET.
            if len(parts) == 3 and parts[0] == "tasks" and parts[1].isascii() and parts[1].isdigit():
                task_id, action = int(parts[1]), parts[2]
                if action == "claim":
                    self.transition(task_id, "pending", "claimed", {"claimed_at": time.time()})
                elif action == "deliver":
                    result = data.get("result")
                    files = data.get("files", [])
                    if not isinstance(result, str) or not isinstance(files, list):
                        self.fail(400, "result must be text and files must be a list")
                    elif len(result.encode("utf-8")) > MAX_TEXT:
                        self.fail(413, "result exceeds 200KB")
                    elif not all(isinstance(f, str) for f in files):
                        self.fail(400, "files must contain strings")
                    else:
                        self.transition(task_id, "claimed", "delivered", {"delivered_at": time.time(), "result": result, "files": json.dumps(files, ensure_ascii=False)})
                elif action == "review":
                    verdict, note = data.get("verdict"), data.get("note", "")
                    if verdict not in ("pass", "return") or not isinstance(note, str):
                        self.fail(400, "verdict must be pass or return and note must be text")
                    else:
                        self.review(task_id, verdict, note)
                elif action == "requeue":
                    # PATCH(M-2): give returned tasks a way back to pending so
                    # a rejected task can be reworked instead of being stuck.
                    self.transition(task_id, "returned", "pending", {
                        "claimed_at": None,
                        "delivered_at": None,
                        "result": None,
                        "review_note": None,
                        "files": "[]",
                    })
                else:
                    self.fail(404, "not found")
                return
            self.fail(404, "not found")
        except OverflowError as e:
            # PATCH(L-6): the oversized body was never consumed; make sure the
            # connection is closed instead of ever being reused.
            self.close_connection = True
            self.fail(413, str(e))
        except ValueError as e:
            self.fail(400, str(e))

    def create_task(self, data):
        title, body, worker = data.get("title"), data.get("body"), data.get("worker")
        priority = data.get("priority", 0)
        if not all(isinstance(v, str) and v.strip() for v in (title, body, worker)):
            self.fail(400, "title, body and worker are required text")
            return
        if len(body.encode("utf-8")) > MAX_TEXT:
            self.fail(413, "body exceeds 200KB")
            return
        if isinstance(priority, bool) or not isinstance(priority, int):
            self.fail(400, "priority must be an integer")
            return
        with WRITE_LOCK, db_conn() as db:
            cur = db.execute("INSERT INTO tasks(title,body,worker,priority,status,created_at) VALUES(?,?,?,?, 'pending', ?)", (title, body, worker, priority, time.time()))
            row = db.execute("SELECT * FROM tasks WHERE id=?", (cur.lastrowid,)).fetchone()
        self.send_json(201, self.task_dict(row))

    def transition(self, task_id, old, new, fields):
        with WRITE_LOCK, db_conn() as db:
            row = db.execute("SELECT id FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                self.fail(404, "task not found")
                return
            # PATCH(L-4): an unused `values = list(fields.values()) + [new, task_id, old]`
            # statement used to sit here; removed. The parameter list is built inline.
            assignments = ",".join(k + "=?" for k in fields)
            cur = db.execute("UPDATE tasks SET status=?, " + assignments + " WHERE id=? AND status=?", [new] + list(fields.values()) + [task_id, old])
            if cur.rowcount == 0:
                self.fail(409, "invalid task state")
                return
            result = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        self.send_json(200, self.task_dict(result))

    def review(self, task_id, verdict, note):
        new = "reviewed" if verdict == "pass" else "returned"
        with WRITE_LOCK, db_conn() as db:
            row = db.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                self.fail(404, "task not found")
                return
            cur = db.execute("UPDATE tasks SET status=?, review_note=? WHERE id=? AND status='delivered'", (new, note, task_id))
            if cur.rowcount == 0:
                self.fail(409, "invalid task state")
                return
            result = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        self.send_json(200, self.task_dict(result))


def main():
    init_db()
    host = os.environ.get("MUSE_BUS_HOST", "127.0.0.1")
    port = int(os.environ.get("MUSE_BUS_PORT", "8765"))
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
