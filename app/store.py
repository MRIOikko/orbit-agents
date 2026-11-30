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
create table if not exists agents (
  id text primary key, parent_id text, name text, role text, instructions text, model text,
  kind text, depth integer, budget integer, used integer default 0, created text);
"""

# The agent tree. Command is the root; the built-in agents hang off it. Budgets count model calls:
# a subagent's budget is taken out of its parent's, so a whole tree can never spend more than its root.
MAX_DEPTH = 3
MAX_CHILDREN = 6  # subagents you (or an agent) create per agent; built-ins don't count
BUILTINS = [
    ("command", None, "Command", "Coordinates the station. Spawn your own agents under it.", 200),
    ("reu-scanner", "command", "REU Scanner", "Finds and ranks NSF REU Sites", 50),
    ("internship-finder", "command", "Internship Finder", "Finds open internships and ranks them for you", 50),
    ("scholarship-finder", "command", "Scholarship Finder", "Ranks well-known scholarships for you", 30),
    ("reu-applier", "command", "REU Applier", "Drafts REU applications", 30),
    ("internship-applier", "command", "Internship Applier", "Drafts internship applications", 30),
    ("scholarship-applier", "command", "Scholarship Applier", "Drafts scholarship applications", 30),
]


class BudgetError(ValueError):
    pass


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str = "orbit.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self.db.executescript(SCHEMA)
        for aid, parent, name, role, budget in BUILTINS:
            self._exec(
                "insert or ignore into agents(id, parent_id, name, role, instructions, model, kind, depth, budget, created) "
                "values (?,?,?,?,?,?,?,?,?,?)",
                (aid, parent, name, role, "", "", "builtin", 0 if parent is None else 1, budget, now()),
            )

    def _exec(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _rows(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # agent tree
    def agent(self, aid: str):
        rows = self._rows("select * from agents where id=?", (aid,))
        return rows[0] if rows else None

    def agents(self):
        return self._rows("select * from agents order by depth, created")

    def children(self, aid: str):
        return self._rows("select * from agents where parent_id=? order by created", (aid,))

    def spawn(self, parent_id: str, name: str, role: str, instructions: str, model: str = "", budget: int = 10) -> dict:
        """Create a subagent. Its budget comes out of the parent's remaining budget."""
        import uuid

        with self.lock:  # check-and-reserve must be atomic: agents spawn from background threads
            p = self.db.execute("select * from agents where id=?", (parent_id,)).fetchone()
            if not p:
                raise KeyError(parent_id)
            if p["depth"] + 1 > MAX_DEPTH:
                raise BudgetError(f"Agents can only nest {MAX_DEPTH} levels deep.")
            n = self.db.execute("select count(*) from agents where parent_id=? and kind='custom'", (parent_id,)).fetchone()[0]
            if n >= MAX_CHILDREN:
                raise BudgetError(f"{p['name']} already has {MAX_CHILDREN} subagents.")
            if budget < 1 or budget > p["budget"] - p["used"]:
                raise BudgetError(f"{p['name']} has {p['budget'] - p['used']} model calls left to give.")
            aid = f"a-{uuid.uuid4().hex[:8]}"
            self.db.execute(
                "insert into agents(id, parent_id, name, role, instructions, model, kind, depth, budget, created) "
                "values (?,?,?,?,?,?,?,?,?,?)",
                (aid, parent_id, name.strip()[:60] or "Subagent", role.strip()[:200], instructions, model.strip(),
                 "custom", p["depth"] + 1, budget, now()),
            )
            self.db.execute("update agents set used = used + ? where id=?", (budget, parent_id))
            self.db.commit()
        return self.agent(aid)

    def charge(self, aid: str):
        """Spend one model call. Raises BudgetError when the agent is out."""
        with self.lock:
            cur = self.db.execute("update agents set used = used + 1 where id=? and used < budget", (aid,))
            self.db.commit()
        if cur.rowcount == 0:
            raise BudgetError("Out of budget.")

    def delete_agent(self, aid: str):
        """Remove a custom agent and its subtree; unspent budget goes back to the parent."""
        with self.lock:  # one locked step, so a double delete or a concurrent spawn can't mint budget or orphans
            a = self.db.execute("select * from agents where id=?", (aid,)).fetchone()
            if not a or a["kind"] != "custom":
                raise ValueError("Only agents you created can be removed.")
            ids, frontier = [aid], [aid]
            while frontier:
                marks = ",".join("?" * len(frontier))
                frontier = [r[0] for r in self.db.execute(f"select id from agents where parent_id in ({marks})", frontier)]
                ids += frontier
            marks = ",".join("?" * len(ids))
            # unspent = what every agent in the subtree still holds (budget lent onward is counted where it went)
            unspent = self.db.execute(f"select sum(budget - used) from agents where id in ({marks})", ids).fetchone()[0]
            self.db.execute("update agents set used = max(0, used - ?) where id=?", (unspent, a["parent_id"]))
            self.db.execute(f"delete from agents where id in ({marks})", ids)
            self.db.commit()

    # log
    def log(self, agent: str, msg: str):
        self._exec("insert into log(agent, ts, msg) values (?,?,?)", (agent, now(), msg))

    def logs(self, limit=200, agent: str | None = None):
        if agent:
            return self._rows("select * from log where agent=? order by id desc limit ?", (agent, limit))
        return self._rows("select * from log order by id desc limit ?", (limit,))

    # runs
    def start_run(self, agent: str, title: str) -> int:
        return self._exec(
            "insert into runs(agent, title, status, started) values (?,?,?,?)", (agent, title, "running", now())
        ).lastrowid

    def finish_run(self, run_id: int, status: str, summary: str):
        self._exec("update runs set status=?, summary=?, finished=? where id=?", (status, summary, now(), run_id))

    def runs(self, limit=100, agent: str | None = None):
        if agent:
            return self._rows("select * from runs where agent=? order by id desc limit ?", (agent, limit))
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

    def prune_opportunities(self, source: str, keep_ids: list[str]) -> int:
        """Drop listings from a source that are no longer found, unless you've drafted for them."""
        marks = ",".join("?" * len(keep_ids)) or "''"
        with self.lock:
            cur = self.db.execute(
                f"delete from opportunities where source=? and id not in ({marks}) "
                "and id not in (select opportunity_id from drafts)", (source, *keep_ids))
            self.db.commit()
        return cur.rowcount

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
