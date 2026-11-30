"""SQLite store: runs (Tasks tab), opportunities (Outputs), drafts (Review), log (Log)."""
import json
import sqlite3
import threading
from datetime import datetime, timezone

SCHEMA = """
create table if not exists runs (
  id integer primary key, agent text, title text, status text, summary text,
  started text, finished text);
create table if not exists opportunities (
  id text primary key, kind text, title text, org text, location text, url text,
  description text, deadline text, score real, reason text, source text, created text);
create table if not exists drafts (
  id integer primary key, agent text, opportunity_id text, content text,
  status text, created text, decided text);
create table if not exists log (id integer primary key, agent text, ts text, msg text);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str = "orbit.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.executescript(SCHEMA)

    def _exec(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # log
    def log(self, agent: str, msg: str):
        self._exec("insert into log(agent, ts, msg) values (?,?,?)", (agent, now(), msg))

    def logs(self, limit=200):
        return self._rows("select * from log order by id desc limit ?", (limit,))

    # runs
    def start_run(self, agent: str, title: str) -> int:
        return self._exec(
            "insert into runs(agent, title, status, started) values (?,?,?,?)", (agent, title, "running", now())
        ).lastrowid

    def finish_run(self, run_id: int, status: str, summary: str):
        self._exec("update runs set status=?, summary=?, finished=? where id=?", (status, summary, now(), run_id))

    def runs(self, limit=100):
        return self._rows("select * from runs order by id desc limit ?", (limit,))

    # opportunities
    def upsert_opportunity(self, o: dict):
        cols = ["id", "kind", "title", "org", "location", "url", "description", "deadline", "score", "reason", "source"]
        vals = [o.get(c) for c in cols]
        self._exec(
            f"insert into opportunities({','.join(cols)}, created) values ({','.join('?' * len(cols))}, ?) "
            f"on conflict(id) do update set {','.join(f'{c}=excluded.{c}' for c in cols[1:])}",
            (*vals, now()),
        )

    def opportunity(self, oid: str):
        rows = self._rows("select * from opportunities where id=?", (oid,))
        return rows[0] if rows else None

    def opportunities(self, kind: str | None = None):
        if kind:
            return self._rows("select * from opportunities where kind=? order by score desc", (kind,))
        return self._rows("select * from opportunities order by kind, score desc")

    # drafts
    def add_draft(self, agent: str, opportunity_id: str, content: dict) -> int:
        return self._exec(
            "insert into drafts(agent, opportunity_id, content, status, created) values (?,?,?,?,?)",
            (agent, opportunity_id, json.dumps(content), "pending", now()),
        ).lastrowid

    def draft(self, did: int):
        rows = self._rows("select * from drafts where id=?", (did,))
        if not rows:
            return None
        d = rows[0]
        d["content"] = json.loads(d["content"])
        return d

    def drafts(self, status: str | None = None):
        sql = "select d.*, o.title as opp_title, o.org as opp_org, o.url as opp_url from drafts d left join opportunities o on o.id=d.opportunity_id"
        rows = self._rows(sql + (" where d.status=?" if status else "") + " order by d.id desc", (status,) if status else ())
        for r in rows:
            r["content"] = json.loads(r["content"])
        return rows

    def decide_draft(self, did: int, status: str, content: dict | None = None):
        if status not in ("approved", "rejected"):
            raise ValueError("status must be approved or rejected")
        if content is not None:
            self._exec("update drafts set content=? where id=?", (json.dumps(content), did))
        self._exec("update drafts set status=?, decided=? where id=?", (status, now(), did))
