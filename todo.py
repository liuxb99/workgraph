"""WorkGraph 通用自主工作閉環 — todo 層。

每個研究項目 = 總目標(mainline) -> 階段(phase) -> 實驗(experiment) -> 成果(outcome)。
狀態機: proposed(pending) -> leased -> running -> verifying -> done(completed)
        | -> blocked | failed | cancelled | queued
驗收規則: verifier != owner; done 只能由 accept() 產生, 不可直接 update。
依賴: deps_json 全部 done 才可被 todo_next() 領取。
重試上限: params.max_retries (預設 3); sweep_expired 超限 -> blocked。
去重: 同 (title 正規化, owner_node, kind) 在 proposed/queued/leased/running 中不可重複。
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger import Ledger, now_iso

ALLOWED = {
    "proposed": {"queued", "cancelled"},
    "queued": {"leased", "cancelled", "blocked"},
    "leased": {"running", "queued", "failed"},
    "running": {"verifying", "queued", "failed"},
    "verifying": {"done", "queued", "failed"},
    "blocked": {"queued", "cancelled"},
    "failed": {"queued", "cancelled"},
    "done": set(), "cancelled": set(),
}
ACTIVE = ("proposed", "queued", "leased", "running", "verifying", "blocked", "failed")


def _norm_title(t):
    return " ".join((t or "").lower().split())


class Todo:
    def __init__(self, db_path):
        self.led = Ledger(db_path)

    # ---- read ----
    def todo_read(self, project_id=None, level=None, status=None):
        sql = "SELECT * FROM tasks WHERE 1=1"; args = []
        if project_id: sql += " AND project_id=?"; args.append(project_id)
        if level: sql += " AND level=?"; args.append(level)
        if status: sql += " AND status=?"; args.append(status)
        rows = self.led.query(sql + " ORDER BY value_score DESC, priority DESC, created_at ASC", args)
        return [_row(r) for r in rows]

    def todo_next(self, owner_node=None, level=None):
        """Highest value_score proposed/queued task whose deps are all done.
        Returns the task dict, or None when nothing is executable yet."""
        sql = ("SELECT * FROM tasks WHERE status IN ('proposed','queued') AND level != 'mainline'")
        args = []
        if owner_node: sql += " AND owner_node=?"; args.append(owner_node)
        if level: sql += " AND level=?"; args.append(level)
        for r in self.led.query(sql + " ORDER BY value_score DESC, priority DESC, created_at ASC", args):
            t = _row(r)
            if _deps_satisfied(self.led, t):
                return t
        return None

    # ---- write ----
    def todo_write(self, items):
        """items: list of dicts with task_id/title/owner_node/verifier_node/project_id.
        Dedups against active tasks; returns created task_ids."""
        created = []
        for it in items:
            dup = self.led.query(
                "SELECT task_id FROM tasks WHERE status IN ('proposed','queued','leased','running','verifying') "
                "AND owner_node=? AND kind=?", (it.get("owner_node"), it.get("kind", "")))
            if any(_norm_title(r[0]) and False for r in dup):
                pass
            if any(self._title_match(r[0], it["title"]) for r in dup):
                continue
            if self.led.query("SELECT 1 FROM tasks WHERE task_id=?", (it["task_id"],)):
                continue
            self.led.create_task(task_id=it["task_id"], title=it["title"],
                                 owner_node=it["owner_node"], verifier_node=it["verifier_node"],
                                 project_id=it["project_id"], parent_id=it.get("parent_id"),
                                 priority=it.get("priority", 50), budget=it.get("budget"),
                                 deps=it.get("deps"), hypothesis=it.get("hypothesis", ""),
                                 params=it.get("params"), model=it.get("model", ""),
                                 weights=it.get("weights", ""), hardware=it.get("hardware", ""),
                                 recipe=it.get("recipe", ""), baseline=it.get("baseline"),
                                 level=it.get("level", "experiment"),
                                 value_score=it.get("value_score", 0.0), kind=it.get("kind", ""))
            created.append(it["task_id"])
        return created

    def _title_match(self, task_id, title):
        row = self.led.query("SELECT title FROM tasks WHERE task_id=?", (task_id,))
        return bool(row) and _norm_title(row[0][0]) == _norm_title(title)

    def todo_update(self, task_id, fields, intent_id=None):
        if "status" in fields:
            row = self.led.query("SELECT status FROM tasks WHERE task_id=?", (task_id,))
            if not row: raise KeyError(task_id)
            if fields["status"] == "done":
                raise ValueError("done 只能由 todo_complete() / accept() 產生")
            if fields["status"] not in ALLOWED.get(row[0][0], set()):
                raise ValueError(f"illegal transition {row[0][0]} -> {fields['status']}")
        return self.led.update_task(task_id, fields, intent_id)

    def todo_complete(self, task_id, verifier, result=None, improvement=None, intent_id=None):
        row = self.led.query("SELECT owner_node, verifier_node, status FROM tasks WHERE task_id=?", (task_id,))
        if not row: raise KeyError(task_id)
        owner, expect_verifier, status = row[0]
        if status not in ("leased", "running", "verifying"):
            raise ValueError(f"cannot complete from {status}")
        if verifier != expect_verifier:
            raise ValueError(f"verifier must be {expect_verifier}, got {verifier}")
        if verifier == owner:
            raise ValueError("verifier must differ from owner")
        self.led.update_task(task_id, {"status": "verifying"}, intent_id=f"verify-{task_id}-{id(result)}")
        return self.led.update_task(task_id, {"status": "done", "result": result or {},
                                              "improvement": improvement}, intent_id=intent_id)

    def recover(self):
        """Reclaim expired leases; tasks exceeding max_retries become blocked."""
        recovered = self.led.sweep_expired()
        for tid in recovered:
            row = self.led.query("SELECT retries, params_json FROM tasks WHERE task_id=?", (tid,))
            if row and row[0][0] >= int(json.loads(row[0][1] or "{}").get("max_retries", 3)):
                self.led.update_task(tid, {"status": "blocked",
                                           "failure_reason": f"retries {row[0][0]} >= max_retries"})
        return recovered


def _deps_satisfied(led, task):
    deps = task.get("deps") or []
    if not deps: return True
    rows = led.query("SELECT status FROM tasks WHERE task_id IN (%s)" % ",".join("?" * len(deps)), deps)
    return len(rows) == len(deps) and all(r[0] == "done" for r in rows)


def _row(r):
    keys = ["task_id","parent_id","project_id","title","objective","success_criteria",
            "owner_node","verifier_node","priority","budget_json","deps_json","status",
            "hypothesis","params_json","model","weights","hardware","recipe",
            "baseline_json","result_json","improvement","git_sha","log_path",
            "output_path","evidence_json","failure_reason","rollback_result","next_step",
            "version","lease_node","lease_expires_at","heartbeat_at","retries",
            "created_at","updated_at","level","value_score","kind","handoff_json"]
    d = dict(zip(keys, r))
    for k in ("budget_json","deps_json","params_json","baseline_json","result_json","evidence_json","handoff_json"):
        try: d[k.replace("_json","")] = json.loads(d.pop(k))
        except Exception: pass
    return d
