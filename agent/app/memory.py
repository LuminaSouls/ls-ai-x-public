"""Persistent memory: conversations, tasks, task steps, long-term notes, approvals. SQLite."""
import contextvars
import json
import sqlite3
import threading
import time
from .config import DB_PATH

_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, task_id INTEGER, role TEXT, content TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, title TEXT, status TEXT, created REAL, updated REAL, result TEXT);
CREATE TABLE IF NOT EXISTS steps(id INTEGER PRIMARY KEY, task_id INTEGER, kind TEXT, data TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, topic TEXT, content TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, task_id INTEGER, tool TEXT, args TEXT, status TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS user_inputs(id INTEGER PRIMARY KEY, task_id INTEGER, question TEXT, answer TEXT, status TEXT, ts REAL);
"""


def conn():
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


_db = conn()
_db.executescript(SCHEMA)
for _t in ("tasks", "notes"):  # LS AI X: every task / note belongs to one user ("owner" or "lic:<CODE>")
    if "owner" not in [r[1] for r in _db.execute(f"PRAGMA table_info({_t})")]:
        _db.execute(f"ALTER TABLE {_t} ADD COLUMN owner TEXT DEFAULT 'owner'")
# v2.1: stopped chats leave the home list (archived=1) but stay readable and known to new chats
if "archived" not in [r[1] for r in _db.execute("PRAGMA table_info(tasks)")]:
    _db.execute("ALTER TABLE tasks ADD COLUMN archived INTEGER DEFAULT 0")
_db.commit()

# Who the current task / request runs for. Set by agent.run_task; read by vault, notes and file tools.
CURRENT_OWNER = contextvars.ContextVar("current_owner", default="owner")


def q(sql, args=(), one=False):
    with _lock:
        cur = _db.execute(sql, args)
        _db.commit()
        rows = [dict(r) for r in cur.fetchall()]
        if sql.strip().upper().startswith("INSERT"):
            return cur.lastrowid
        return (rows[0] if rows else None) if one else rows


# ---- tasks
def create_task(title, owner="owner"):
    now = time.time()
    return q("INSERT INTO tasks(title,status,created,updated,owner) VALUES(?,?,?,?,?)", (title, "queued", now, now, owner))


def set_task(task_id, status, result=None):
    q("UPDATE tasks SET status=?, updated=?, result=COALESCE(?,result) WHERE id=?", (status, time.time(), result, task_id))


def get_task(task_id):
    return q("SELECT * FROM tasks WHERE id=?", (task_id,), one=True)


def list_tasks(limit=50, owner="owner", archived=0):
    return q("SELECT * FROM tasks WHERE owner=? AND COALESCE(archived,0)=? ORDER BY updated DESC LIMIT ?", (owner, archived, limit))


def set_archived(task_id, archived=1):
    q("UPDATE tasks SET archived=?, updated=? WHERE id=?", (archived, time.time(), task_id))


def recent_tasks(owner, exclude=None, limit=12):
    """Other chats of this user (newest first) so a new chat knows what was already done."""
    return q("SELECT id,title,status,result,updated FROM tasks WHERE owner=? AND id<>? ORDER BY updated DESC LIMIT ?",
             (owner, exclude or 0, limit))


def cancel_pending(task_id):
    """A stopped task must not leave questions / approvals waiting in the bell."""
    q("UPDATE approvals SET status='rejected' WHERE task_id=? AND status='pending'", (task_id,))
    q("UPDATE user_inputs SET status='cancelled' WHERE task_id=? AND status='pending'", (task_id,))


def pending_for_task(task_id):
    return {"questions": [r["id"] for r in q("SELECT id FROM user_inputs WHERE task_id=? AND status='pending'", (task_id,))],
            "approvals": [r["id"] for r in q("SELECT id FROM approvals WHERE task_id=? AND status='pending'", (task_id,))]}


def unfinished_tasks():
    return q("SELECT * FROM tasks WHERE status IN ('queued','running') ORDER BY id")


# ---- messages (the LLM transcript of each task, so work can resume after restart)
def add_message(task_id, role, content):
    if not isinstance(content, str):
        content = json.dumps(content)
    return q("INSERT INTO messages(task_id,role,content,ts) VALUES(?,?,?,?)", (task_id, role, content, time.time()))


def task_messages(task_id):
    return q("SELECT * FROM messages WHERE task_id=? ORDER BY id", (task_id,))


# ---- steps (for the live activity feed)
def add_step(task_id, kind, data):
    # Keep the complete event.  Large code/results are useful for resume and are
    # streamed to the UI without an arbitrary 20k limit.
    return q("INSERT INTO steps(task_id,kind,data,ts) VALUES(?,?,?,?)", (task_id, kind, json.dumps(data, ensure_ascii=False), time.time()))


def steps_since(after_id=0, task_id=None, owner="owner"):
    if task_id:
        return q("SELECT * FROM steps WHERE id>? AND task_id=? ORDER BY id", (after_id, task_id))
    return q("SELECT s.* FROM steps s JOIN tasks t ON t.id=s.task_id WHERE s.id>? AND t.owner=? ORDER BY s.id LIMIT 500", (after_id, owner))


# ---- long-term notes
def remember(topic, content):
    return q("INSERT INTO notes(topic,content,ts,owner) VALUES(?,?,?,?)", (topic, content, time.time(), CURRENT_OWNER.get()))


def recall(query="", limit=20, owner=None):
    like = f"%{query}%"
    return q("SELECT topic,content,ts FROM notes WHERE owner=? AND (topic LIKE ? OR content LIKE ?) ORDER BY id DESC LIMIT ?",
             (owner or CURRENT_OWNER.get(), like, like, limit))


# ---- approvals & questions to the owner
def request_approval(task_id, tool, args):
    return q("INSERT INTO approvals(task_id,tool,args,status,ts) VALUES(?,?,?,?,?)", (task_id, tool, json.dumps(args), "pending", time.time()))


def approval(aid):
    return q("SELECT * FROM approvals WHERE id=?", (aid,), one=True)


def decide_approval(aid, ok):
    q("UPDATE approvals SET status=? WHERE id=?", ("approved" if ok else "rejected", aid))


def pending_approvals(owner="owner"):
    return q("SELECT a.* FROM approvals a JOIN tasks t ON t.id=a.task_id WHERE a.status='pending' AND t.owner=?", (owner,))


def ask_user(task_id, question):
    return q("INSERT INTO user_inputs(task_id,question,status,ts) VALUES(?,?,?,?)", (task_id, question, "pending", time.time()))


def user_input(iid):
    return q("SELECT * FROM user_inputs WHERE id=?", (iid,), one=True)


def answer_user_input(iid, answer):
    q("UPDATE user_inputs SET answer=?, status='answered' WHERE id=?", (answer, iid))


def pending_inputs(owner="owner"):
    return q("SELECT u.id,u.task_id,u.question,u.ts FROM user_inputs u JOIN tasks t ON t.id=u.task_id WHERE u.status='pending' AND t.owner=?", (owner,))


def task_owner(task_id):
    t = get_task(task_id)
    return t["owner"] if t else None
