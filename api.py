"""UL7 WorkGraph scheduling API (Phase 2).

Stdlib-only HTTP server. UL7 is the sole writer; other nodes submit intents
via POST. All mutations are idempotent via intent_id and audit-chained.

Endpoints:
  GET  /health
  GET  /monitor            - node/task/lease summary (no Muse dependency)
  POST /nodes/{id}/heartbeat
  POST /tasks              - create (JSON body, requires task_id/title/owner_node/verifier_node/project_id)
  POST /tasks/{id}/lease   - {node, ttl_s}
  POST /tasks/{id}/renew   - {node, ttl_s}
  POST /tasks/{id}/release - {node, status}
  POST /tasks/{id}/update  - {fields, intent_id}
  POST /tasks/{id}/evidence- {kind, uri, sha256, note}
  POST /tasks/{id}/accept  - independent acceptance: verifier != owner, sets status=done
  GET  /tasks?status=&owner_node=
  POST /sweep              - reclaim expired leases
  POST /backup
"""
import json, os, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger import Ledger

DB_PATH = os.environ.get("WG_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "workgraph.db"))
LOCK = threading.RLock()

def _row_task(r):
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

class Handler(BaseHTTPRequestHandler):
    led = None
    def log_message(self, *a): pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        import traceback
        try:
            return self._do_get()
        except Exception:
            traceback.print_exc()
            return self._send(500, {"error": "handler error"})

    def _do_get(self):
        u = urlparse(self.path)
        with LOCK:
            if u.path == "/health":
                return self._send(200, {"ok": True, "service": "workgraph", "db": self.led.path})
            if u.path == "/monitor":
                nodes = self.led.node_freshness()
                counts = self.led.query("SELECT status, COUNT(*) FROM tasks GROUP BY status")
                by_level = self.led.query("SELECT level, status, COUNT(*) FROM tasks GROUP BY level, status")
                leases = self.led.query("SELECT task_id,node,expires_at FROM leases")
                gpu = self.led.query("SELECT node,task_id,holder,expires_at FROM gpu_locks")
                return self._send(200, {"nodes": nodes, "task_counts": dict(counts),
                                        "by_level": [{"level": r[0], "status": r[1], "count": r[2]} for r in by_level],
                                        "active_leases": leases, "gpu_locks": gpu,
                                        "audit_ok": self.led.verify_audit_chain()[0]})
            if u.path == "/notes":
                q = parse_qs(u.query)
                return self._send(200, {"notes": self.led.latest_notes(int(q.get("limit", ["5"])[0]))})
            if u.path == "/graph":
                q = parse_qs(u.query)
                ft, fi = q.get("from_type", ["task"])[0], q.get("from_id", [""])[0]
                depth = int(q.get("depth", ["1"])[0])
                return self._send(200, {"neighbors": self.led.graph_neighbors(ft, fi, depth)})
            if u.path == "/tasks":
                q = parse_qs(u.query)
                sql = "SELECT * FROM tasks WHERE 1=1"; args = []
                if "status" in q: sql += " AND status=?"; args.append(q["status"][0])
                if "owner_node" in q: sql += " AND owner_node=?"; args.append(q["owner_node"][0])
                rows = self.led.query(sql + " ORDER BY priority DESC", args)
                return self._send(200, {"tasks": [_row_task(r) for r in rows]})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        try:
            body = self._body()
            with LOCK:
                parts = [p for p in u.path.split("/") if p]
                if u.path == "/notes":
                    self.led.add_note(body.get("kind", "note"), body.get("content", {}),
                                      body.get("task_id"), int(body.get("round_no", 0)))
                    return self._send(201, {"ok": True})
                if u.path == "/backup":
                    return self._send(200, {"backup": self.led.backup()})
                if u.path == "/sweep":
                    return self._send(200, {"recovered": self.led.sweep_expired()})
                if parts[:1] == ["nodes"] and len(parts) == 3 and parts[2] == "heartbeat":
                    self.led.heartbeat(parts[1], body.get("task_id"),
                                       source=body.get("source", ""), hw=body.get("hw"))
                    return self._send(200, {"ok": True, "node": parts[1]})
                if parts[:1] == ["nodes"] and len(parts) == 3 and parts[2] == "gpu":
                    if body.get("action") == "release":
                        self.led.release_gpu(parts[1], body["task_id"])
                        return self._send(200, {"result": "released"})
                    return self._send(200, {"result": self.led.acquire_gpu(parts[1], body["task_id"],
                                                                          body.get("holder", parts[1]),
                                                                          int(body.get("ttl_s", 900)))})
                if parts == ["links"]:
                    self.led.add_link(body["from_type"], body["from_id"], body["to_type"], body["to_id"],
                                      body["relation"], body.get("note", ""))
                    return self._send(201, {"ok": True})
                if parts == ["tasks"]:
                    req = ("task_id","title","owner_node","verifier_node","project_id")
                    if any(k not in body for k in req):
                        return self._send(400, {"error": "missing fields: " + ",".join(req)})
                    self.led.create_task(**{k: body[k] for k in req if k in body},
                                         objective=body.get("objective",""),
                                         success_criteria=body.get("success_criteria",""),
                                         parent_id=body.get("parent_id"),
                                         priority=body.get("priority",50),
                                         budget=body.get("budget"), deps=body.get("deps"),
                                         hypothesis=body.get("hypothesis",""),
                                         params=body.get("params"), model=body.get("model",""),
                                         weights=body.get("weights",""), hardware=body.get("hardware",""),
                                         recipe=body.get("recipe",""), baseline=body.get("baseline"),
                                         level=body.get("level","experiment"),
                                         value_score=body.get("value_score", 0.0),
                                         kind=body.get("kind",""))
                    return self._send(201, {"ok": True, "task_id": body["task_id"]})
                if len(parts) == 3 and parts[0] == "tasks":
                    tid, action = parts[1], parts[2]
                    if action == "handoff":
                        self.led.handoff(tid, body["from_node"], body["to_node"], body.get("spec"))
                        return self._send(200, {"ok": True, "task_id": tid, "owner": body["to_node"]})
                    if action == "lease":
                        return self._send(200, {"result": self.led.acquire_lease(tid, body["node"], int(body.get("ttl_s", 300)))})
                    if action == "renew":
                        return self._send(200, {"result": self.led.renew_lease(tid, body["node"], int(body.get("ttl_s", 300)))})
                    if action == "release":
                        self.led.release_lease(tid, body["node"], body.get("status", "queued"))
                        return self._send(200, {"ok": True})
                    if action == "update":
                        return self._send(200, {"result": self.led.update_task(tid, body["fields"], body.get("intent_id"))})
                    if action == "evidence":
                        eid = self.led.add_evidence(tid, body["kind"], body["uri"],
                                                    body.get("sha256", ""), body.get("note", ""))
                        return self._send(201, {"evidence_id": eid})
                    if action == "accept":
                        row = self.led.query("SELECT owner_node, verifier_node, status FROM tasks WHERE task_id=?", (tid,))
                        if not row: return self._send(404, {"error": "task not found"})
                        owner, verifier, status = row[0]
                        if body.get("verifier") != verifier:
                            return self._send(403, {"error": f"verifier must be {verifier}, got {body.get('verifier')}"})
                        if body.get("verifier") == owner:
                            return self._send(403, {"error": "verifier must differ from owner"})
                        if status not in ("leased", "running", "verifying"):
                            return self._send(409, {"error": f"cannot accept from status {status}"})
                        self.led.update_task(tid, {"status": "done", "result": body.get("result", {}),
                                                   "improvement": body.get("improvement")}, intent_id=body.get("intent_id"))
                        return self._send(200, {"ok": True, "task_id": tid, "status": "done"})
                    return self._send(404, {"error": "unknown action"})
        except KeyError as e:
            return self._send(404, {"error": f"unknown task {e}"})
        except Exception as e:
            return self._send(500, {"error": str(e)})
        return self._send(404, {"error": "not found"})

def main():
    port = int(os.environ.get("WG_PORT", "7701"))
    host = os.environ.get("WG_HOST", "0.0.0.0")
    Handler.led = Ledger(DB_PATH)
    rec = Handler.led.startup_recovery()
    print(f"workgraph API on {host}:{port} db={DB_PATH} startup_recovery={rec}", flush=True)
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.serve_forever()

if __name__ == "__main__":
    main()
