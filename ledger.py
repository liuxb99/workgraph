"""UL7 WorkGraph research ledger: single-writer SQLite, WAL, leases, audit.

Design (Phase 1, 2026-12-29):
- UL7 is the ONLY writer. Other nodes submit intents via API (future) or
  local calls; no shared-disk multi-writer access.
- BEGIN IMMEDIATE transactions; busy_timeout 5000; WAL journal.
- Idempotent updates keyed by (task_id, version) and (intent_id).
- Leases: acquire/renew/release with expiry; sweeper reclaims expired leases.
- Audit: append-only action chain, sha256-linked (mirrors one/internal/workgraph).
- Schema version in meta; migrate() applies ordered migrations.
- Backup: sqlite backup API to .bak files, keep last 5.
"""
import hashlib, json, os, sqlite3, time, uuid
from datetime import datetime, timezone

SCHEMA_VERSION = 3

MIGRATIONS = {
1: """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS nodes(
  node_id TEXT PRIMARY KEY, role TEXT NOT NULL, host TEXT NOT NULL,
  gpu TEXT DEFAULT '', status TEXT NOT NULL DEFAULT 'unknown',
  last_heartbeat TEXT, heartbeat_interval_s INTEGER NOT NULL DEFAULT 60,
  meta_json TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tasks(
  task_id TEXT PRIMARY KEY, parent_id TEXT, project_id TEXT NOT NULL,
  title TEXT NOT NULL, objective TEXT NOT NULL DEFAULT '',
  success_criteria TEXT NOT NULL DEFAULT '', owner_node TEXT NOT NULL,
  verifier_node TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 50,
  budget_json TEXT NOT NULL DEFAULT '{}', deps_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'proposed',
  hypothesis TEXT NOT NULL DEFAULT '', params_json TEXT NOT NULL DEFAULT '{}',
  model TEXT NOT NULL DEFAULT '', weights TEXT NOT NULL DEFAULT '',
  hardware TEXT NOT NULL DEFAULT '', recipe TEXT NOT NULL DEFAULT '',
  baseline_json TEXT NOT NULL DEFAULT '{}', result_json TEXT NOT NULL DEFAULT '{}',
  improvement REAL, git_sha TEXT NOT NULL DEFAULT '', log_path TEXT NOT NULL DEFAULT '',
  output_path TEXT NOT NULL DEFAULT '', evidence_json TEXT NOT NULL DEFAULT '[]',
  failure_reason TEXT NOT NULL DEFAULT '', rollback_result TEXT NOT NULL DEFAULT '',
  next_step TEXT NOT NULL DEFAULT '', version INTEGER NOT NULL DEFAULT 1,
  lease_node TEXT, lease_expires_at TEXT, heartbeat_at TEXT,
  retries INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS leases(
  task_id TEXT PRIMARY KEY, node TEXT NOT NULL,
  acquired_at TEXT NOT NULL, expires_at TEXT NOT NULL, renewed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, intent_id TEXT NOT NULL UNIQUE,
  op TEXT NOT NULL, task_id TEXT, payload_json TEXT NOT NULL,
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS evidence(
  evidence_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, kind TEXT NOT NULL,
  uri TEXT NOT NULL, sha256 TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, priority DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_owner ON tasks(owner_node, status);
CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(parent_id);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence(task_id);
""",
2: """
ALTER TABLE nodes ADD COLUMN hw_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE nodes ADD COLUMN heartbeat_source TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN level TEXT NOT NULL DEFAULT 'experiment';
ALTER TABLE tasks ADD COLUMN value_score REAL NOT NULL DEFAULT 0.0;
ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT '';
ALTER TABLE tasks ADD COLUMN handoff_json TEXT NOT NULL DEFAULT '{}';
CREATE TABLE IF NOT EXISTS links(
  from_type TEXT NOT NULL, from_id TEXT NOT NULL,
  to_type TEXT NOT NULL, to_id TEXT NOT NULL,
  relation TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_links_from ON links(from_type, from_id);
CREATE INDEX IF NOT EXISTS idx_links_to ON links(to_type, to_id);
CREATE TABLE IF NOT EXISTS gpu_locks(
  node TEXT PRIMARY KEY, task_id TEXT NOT NULL, holder TEXT NOT NULL,
  acquired_at TEXT NOT NULL, expires_at TEXT NOT NULL);
""",
3: """
CREATE TABLE IF NOT EXISTS research_notes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, kind TEXT NOT NULL,
  content_json TEXT NOT NULL, task_id TEXT, round_no INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_notes_at ON research_notes(at);
""",
}

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

def _iso_after(seconds):
    return datetime.fromtimestamp(time.time() + seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

def _parse_iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))

class Ledger:
    def __init__(self, path):
        self.path = path
        self.db = sqlite3.connect(path, timeout=5.0, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=5000")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.migrate()

    def migrate(self):
        # executescript() commits any pending transaction first, so schema
        # creation runs outside an explicit BEGIN; meta insert is then a
        # single atomic statement on its own.
        cur = self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if not cur:
            for v in sorted(MIGRATIONS):
                self.db.executescript(MIGRATIONS[v])
                self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)", (str(v),))
        else:
            cur_v = int(self.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
            for v in sorted(MIGRATIONS):
                if v > cur_v:
                    self.db.executescript(MIGRATIONS[v])
                    self.db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('schema_version',?)", (str(v),))

    def _audit(self, tx, intent_id, op, task_id, payload):
        prev = tx.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        prev_hash = prev[0] if prev else "0" * 64
        raw = intent_id + "|" + op + "|" + (task_id or "") + "|" + json.dumps(payload, sort_keys=True, ensure_ascii=False) + "|" + prev_hash
        h = hashlib.sha256(raw.encode()).hexdigest()
        tx.execute("INSERT INTO audit(intent_id,op,task_id,payload_json,prev_hash,hash,at) VALUES(?,?,?,?,?,?,?)",
                   (intent_id, op, task_id, json.dumps(payload, sort_keys=True, ensure_ascii=False), prev_hash, h, now_iso()))

    def _tx(self, fn):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            r = fn(self.db)
            self.db.execute("COMMIT")
            return r
        except Exception:
            self.db.execute("ROLLBACK"); raise

    def upsert_node(self, node_id, role, host, gpu="", meta=None):
        def fn(tx):
            tx.execute("""INSERT INTO nodes(node_id,role,host,gpu,status,updated_at,meta_json)
                          VALUES(?,?,?,?, 'online', ?, ?)
                          ON CONFLICT(node_id) DO UPDATE SET role=excluded.role, host=excluded.host,
                          gpu=excluded.gpu, meta_json=excluded.meta_json, updated_at=excluded.updated_at""",
                       (node_id, role, host, gpu, now_iso(), json.dumps(meta or {}, ensure_ascii=False)))
        self._tx(fn)

    def heartbeat(self, node_id, task_id=None, source="", hw=None):
        def fn(tx):
            tx.execute("UPDATE nodes SET last_heartbeat=?, status=?, heartbeat_source=?, hw_json=? WHERE node_id=?",
                       (now_iso(), "online" if source == "self" else "unknown", source,
                        json.dumps(hw or {}, ensure_ascii=False), node_id))
            if task_id:
                tx.execute("UPDATE tasks SET heartbeat_at=?, updated_at=? WHERE task_id=?", (now_iso(), now_iso(), task_id))
        self._tx(fn)

    def node_freshness(self, seconds=120, stale_seconds=600):
        """ONLINE (self heartbeat < seconds), STALE (< stale_seconds),
        OFFLINE (older or never). BUSY if the node holds a leased/running
        task, IDLE if online with no active task. Tailscale presence alone
        is never treated as research-process liveness."""
        busy = {r[0]: r[1] for r in self.query(
            "SELECT lease_node, task_id FROM tasks WHERE status IN ('leased','running') AND lease_node IS NOT NULL")}
        out = []
        for row in self.query("SELECT node_id, role, host, gpu, last_heartbeat, heartbeat_source, hw_json FROM nodes"):
            node_id, role, host, gpu, last_hb, source, hw_json = row
            age = None
            if last_hb:
                age = time.time() - _parse_iso(last_hb).timestamp()
            if age is None:
                state = "OFFLINE"; fail_reason = "no heartbeat ever recorded"
            elif age < seconds and source == "self":
                state = "BUSY" if node_id in busy else "IDLE"; fail_reason = ""
            elif age < stale_seconds:
                state = "STALE"; fail_reason = f"heartbeat age {age:.0f}s >= fresh threshold {seconds}s (source='{source}')"
            else:
                state = "OFFLINE"; fail_reason = f"heartbeat age {age:.0f}s >= stale threshold {stale_seconds}s (source='{source}')"
            out.append({"node_id": node_id, "role": role, "host": host, "gpu": gpu, "registered": True,
                        "last_heartbeat": last_hb, "heartbeat_age_s": round(age, 1) if age is not None else None,
                        "heartbeat_source": source, "hw": json.loads(hw_json or "{}"),
                        "state": state, "fail_reason": fail_reason, "active_task": busy.get(node_id),
                        "online": state in ("IDLE", "BUSY")})
        return out

    def add_note(self, kind, content, task_id=None, round_no=0):
        def fn(tx):
            cur = tx.execute("INSERT INTO research_notes(at,kind,content_json,task_id,round_no) VALUES(?,?,?,?,?)",
                             (now_iso(), kind, json.dumps(content, ensure_ascii=False), task_id, int(round_no)))
            return cur.lastrowid
        return self._tx(fn)

    def latest_notes(self, limit=5):
        out = []
        for at, kind, content, task_id, round_no in self.query(
                "SELECT at,kind,content_json,task_id,round_no FROM research_notes ORDER BY id DESC LIMIT ?", (limit,)):
            out.append({"at": at, "kind": kind, "content": json.loads(content), "task_id": task_id, "round_no": round_no})
        return out

    def pending_count(self):
        return self.query("SELECT COUNT(*) FROM tasks WHERE status IN ('proposed','queued') AND level != 'mainline'")[0][0]

    def active_tasks(self):
        return self.query("SELECT task_id, owner_node, verifier_node, title, status FROM tasks "
                          "WHERE status IN ('leased','running','verifying')")

    def create_task(self, *, task_id, title, objective="", success_criteria="", owner_node,
                    verifier_node, project_id, parent_id=None, priority=50, budget=None,
                    deps=None, hypothesis="", params=None, model="", weights="",
                    hardware="", recipe="", baseline=None, level="experiment",
                    value_score=0.0, kind=""):
        if level not in ("mainline", "phase", "experiment", "outcome"):
            raise ValueError(f"bad level {level}")
        def fn(tx):
            tx.execute("""INSERT INTO tasks(task_id,parent_id,project_id,title,objective,success_criteria,
                          owner_node,verifier_node,priority,budget_json,deps_json,hypothesis,params_json,
                          model,weights,hardware,recipe,baseline_json,status,version,created_at,updated_at,
                          level,value_score,kind)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (task_id, parent_id, project_id, title, objective, success_criteria,
                        owner_node, verifier_node, priority,
                        json.dumps(budget or {}, ensure_ascii=False),
                        json.dumps(deps or [], ensure_ascii=False), hypothesis,
                        json.dumps(params or {}, ensure_ascii=False), model, weights,
                        hardware, recipe, json.dumps(baseline or {}, ensure_ascii=False),
                        "proposed", 1, now_iso(), now_iso(), level, float(value_score), kind))
            self._audit(tx, uuid.uuid4().hex, "create", task_id, {"title": title, "owner": owner_node, "level": level})
        self._tx(fn)

    def update_task(self, task_id, fields, intent_id=None):
        """Idempotent field update keyed by intent_id; bumps version."""
        mapping = {"deps": "deps_json", "budget": "budget_json", "params": "params_json",
                   "baseline": "baseline_json", "result": "result_json", "evidence": "evidence_json"}
        def fn(tx):
            iid = intent_id or uuid.uuid4().hex
            if tx.execute("SELECT 1 FROM audit WHERE intent_id=?", (iid,)).fetchone():
                return "duplicate"
            row = tx.execute("SELECT version FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise KeyError(task_id)
            cols, vals = [], []
            for k, v in fields.items():
                col = mapping.get(k, k)
                vals.append(json.dumps(v, ensure_ascii=False) if col.endswith("_json") and not isinstance(v, str) else v)
                cols.append(f"{col}=?")
            vals += [row[0] + 1, now_iso()]
            sql = f"UPDATE tasks SET {', '.join(cols)}, version=?, updated_at=? WHERE task_id=?"
            tx.execute(sql, tuple(vals) + (task_id,))
            self._audit(tx, iid, "update", task_id, fields)
            return "ok"
        return self._tx(fn)

    def acquire_lease(self, task_id, node, ttl_s=300):
        def fn(tx):
            row = tx.execute("SELECT status, lease_expires_at FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise KeyError(task_id)
            if row[0] in ("done", "failed", "cancelled", "blocked"):
                return "not_leasable"
            if row[0] in ("leased", "running") and row[1] and _parse_iso(row[1]).timestamp() > time.time():
                return "held"
            exp_iso = _iso_after(ttl_s)
            tx.execute("INSERT INTO leases(task_id,node,acquired_at,expires_at,renewed_at) VALUES(?,?,?,?,?) "
                       "ON CONFLICT(task_id) DO UPDATE SET node=excluded.node, acquired_at=excluded.acquired_at, "
                       "expires_at=excluded.expires_at, renewed_at=excluded.renewed_at",
                       (task_id, node, now_iso(), exp_iso, now_iso()))
            tx.execute("UPDATE tasks SET status='leased', lease_node=?, lease_expires_at=?, heartbeat_at=?, updated_at=? WHERE task_id=?",
                       (node, exp_iso, now_iso(), now_iso(), task_id))
            self._audit(tx, uuid.uuid4().hex, "lease_acquire", task_id, {"node": node, "ttl_s": ttl_s})
            return "acquired"
        return self._tx(fn)

    def renew_lease(self, task_id, node, ttl_s=300):
        def fn(tx):
            row = tx.execute("SELECT node FROM leases WHERE task_id=?", (task_id,)).fetchone()
            if not row or row[0] != node:
                return "not_holder"
            exp_iso = _iso_after(ttl_s)
            tx.execute("UPDATE leases SET expires_at=?, renewed_at=? WHERE task_id=?", (exp_iso, now_iso(), task_id))
            tx.execute("UPDATE tasks SET lease_expires_at=?, heartbeat_at=?, updated_at=? WHERE task_id=?",
                       (exp_iso, now_iso(), now_iso(), task_id))
            return "renewed"
        return self._tx(fn)

    def release_lease(self, task_id, node, new_status="queued"):
        def fn(tx):
            row = tx.execute("SELECT status FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            tx.execute("DELETE FROM leases WHERE task_id=? AND node=?", (task_id, node))
            if row and row[0] == "done":
                # Preserve terminal done: only clear lease fields.
                tx.execute("UPDATE tasks SET lease_node=NULL, lease_expires_at=NULL, updated_at=? WHERE task_id=?",
                           (now_iso(), task_id))
            else:
                tx.execute("UPDATE tasks SET status=?, lease_node=NULL, lease_expires_at=NULL, updated_at=? WHERE task_id=?",
                           (new_status, now_iso(), task_id))
            self._audit(tx, uuid.uuid4().hex, "lease_release", task_id, {"node": node, "status": new_status})
        self._tx(fn)

    def sweep_expired(self, now=None):
        now = now or time.time()
        def fn(tx):
            recovered = []
            for task_id, node in tx.execute("SELECT task_id, node FROM leases").fetchall():
                r = tx.execute("SELECT expires_at FROM leases WHERE task_id=?", (task_id,)).fetchone()
                if r and _parse_iso(r[0]).timestamp() < now:
                    tx.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
                    tx.execute("UPDATE tasks SET status='queued', lease_node=NULL, lease_expires_at=NULL, retries=retries+1, updated_at=? WHERE task_id=?",
                               (now_iso(), task_id))
                    self._audit(tx, uuid.uuid4().hex, "lease_expired", task_id, {"node": node})
                    recovered.append(task_id)
            return recovered
        return self._tx(fn)

    def verify_audit_chain(self):
        prev = "0" * 64
        for intent_id, op, task_id, payload, prev_hash, h in self.db.execute(
                "SELECT intent_id,op,task_id,payload_json,prev_hash,hash FROM audit ORDER BY seq"):
            if prev_hash != prev:
                return False, "prev mismatch"
            raw = intent_id + "|" + op + "|" + (task_id or "") + "|" + payload + "|" + prev_hash
            if hashlib.sha256(raw.encode()).hexdigest() != h:
                return False, "hash mismatch"
            prev = h
        return True, "ok"

    def add_evidence(self, task_id, kind, uri, sha256="", note=""):
        def fn(tx):
            eid = "ev_" + uuid.uuid4().hex[:12]
            tx.execute("INSERT INTO evidence(evidence_id,task_id,kind,uri,sha256,note,created_at) VALUES(?,?,?,?,?,?,?)",
                       (eid, task_id, kind, uri, sha256, note, now_iso()))
            self._audit(tx, uuid.uuid4().hex, "evidence", task_id, {"kind": kind, "uri": uri})
            return eid
        return self._tx(fn)

    def handoff(self, task_id, from_node, to_node, spec=None):
        """Cross-node handoff: transfer ownership, queue for the next node,
        keep input version / expected output / acceptance in handoff_json."""
        def fn(tx):
            row = tx.execute("SELECT status, lease_node FROM tasks WHERE task_id=?", (task_id,)).fetchone()
            if not row:
                raise KeyError(task_id)
            if row[1] and row[1] != from_node:
                raise ValueError(f"lease held by {row[1]}, not {from_node}")
            tx.execute("DELETE FROM leases WHERE task_id=?", (task_id,))
            tx.execute("UPDATE tasks SET owner_node=?, status='queued', lease_node=NULL, lease_expires_at=NULL, "
                       "handoff_json=?, updated_at=? WHERE task_id=?",
                       (to_node, json.dumps({"from": from_node, "to": to_node, **(spec or {}), "at": now_iso()},
                                             ensure_ascii=False), now_iso(), task_id))
            self._audit(tx, uuid.uuid4().hex, "handoff", task_id, {"from": from_node, "to": to_node})
            return "ok"
        return self._tx(fn)

    def acquire_gpu(self, node, task_id, holder, ttl_s=900):
        def fn(tx):
            row = tx.execute("SELECT task_id, expires_at FROM gpu_locks WHERE node=?", (node,)).fetchone()
            if row and _parse_iso(row[1]).timestamp() > time.time() and row[0] != task_id:
                return "held_by_" + row[0]
            tx.execute("INSERT INTO gpu_locks(node,task_id,holder,acquired_at,expires_at) VALUES(?,?,?,?,?) "
                       "ON CONFLICT(node) DO UPDATE SET task_id=excluded.task_id, holder=excluded.holder, "
                       "acquired_at=excluded.acquired_at, expires_at=excluded.expires_at",
                       (node, task_id, holder, now_iso(), _iso_after(ttl_s)))
            return "acquired"
        return self._tx(fn)

    def release_gpu(self, node, task_id):
        def fn(tx):
            tx.execute("DELETE FROM gpu_locks WHERE node=? AND task_id=?", (node, task_id))
        self._tx(fn)

    def add_link(self, from_type, from_id, to_type, to_id, relation, note=""):
        def fn(tx):
            tx.execute("INSERT INTO links(from_type,from_id,to_type,to_id,relation,note,created_at) VALUES(?,?,?,?,?,?,?)",
                       (from_type, from_id, to_type, to_id, relation, note, now_iso()))
            self._audit(tx, uuid.uuid4().hex, "link", None, {"from": [from_type, from_id], "to": [to_type, to_id], "relation": relation})
        self._tx(fn)

    def graph_neighbors(self, from_type, from_id, depth=1):
        """BFS over links, returns dicts with direction."""
        seen = {(from_type, from_id)}; frontier = [(from_type, from_id)]; out = []
        for _ in range(max(1, depth)):
            nxt = []
            for t, i in frontier:
                for row in self.query("SELECT to_type,to_id,relation FROM links WHERE from_type=? AND from_id=?", (t, i)):
                    out.append({"from_type": t, "from_id": i, "to_type": row[0], "to_id": row[1], "relation": row[2], "dir": "out"})
                    if (row[0], row[1]) not in seen: seen.add((row[0], row[1])); nxt.append((row[0], row[1]))
                for row in self.query("SELECT from_type,from_id,relation FROM links WHERE to_type=? AND to_id=?", (t, i)):
                    out.append({"from_type": row[0], "from_id": row[1], "to_type": t, "to_id": i, "relation": row[2], "dir": "in"})
                    if (row[0], row[1]) not in seen: seen.add((row[0], row[1])); nxt.append((row[0], row[1]))
            frontier = nxt
            if not frontier: break
        return out

    @staticmethod
    def compute_value_score(params):
        """value_score = 0.40*value + 0.30*verifiability + 0.20*frequency - 0.10*cost_norm
        (all inputs 0..1; cost_norm 0=cheap, 1=expensive)."""
        def g(k): 
            try: return max(0.0, min(1.0, float(params.get(k, 0.5))))
            except Exception: return 0.5
        return round(0.40 * g("value") + 0.30 * g("verifiability") + 0.20 * g("frequency") - 0.10 * g("cost"), 4)

    def revalue(self, task_id):
        row = self.query("SELECT params_json FROM tasks WHERE task_id=?", (task_id,))
        if not row: raise KeyError(task_id)
        score = self.compute_value_score(json.loads(row[0] or "{}"))
        self.update_task(task_id, {"value_score": score})
        return score

    def startup_recovery(self):
        """On API restart: reclaim expired leases (leases + tasks) and report."""
        recovered = self.sweep_expired()
        return {"recovered": recovered, "audit_ok": self.verify_audit_chain()[0]}

    def backup(self, keep=5):
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = f"{self.path}.bak_{ts}"
        dst = sqlite3.connect(dest)
        self.db.backup(dst)
        dst.close()
        d = os.path.dirname(self.path) or "."
        baks = sorted(f for f in os.listdir(d) if f.startswith(os.path.basename(self.path) + ".bak_"))
        for old in baks[:-keep]:
            os.remove(os.path.join(d, old))
        return dest

    def query(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()
