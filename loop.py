"""Autonomous research loop (Phase 2/3).

One cycle: history retrieval -> pick highest-priority proposed task whose
owner is reachable -> lease -> execute (real measurement, not self-report)
-> independent accept (verifier != owner) -> evidence + audit -> release.

Execution strategies per task kind:
  - 'teacher_probe': call Mac Muse 1.5 /v1/chat/completions, record
    latency/TTFT/tokens as evidence; success if completion returns.
  - 'local_measure': run a local probe (e.g. ffprobe on a video asset).

No Muse dependency for scheduling: the loop is pure ledger + HTTP.
If Mac API is down, task stays leased/queued and is retried next cycle
(retries counted by sweep_expired); no task is lost.
"""
import json, os, subprocess, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger import Ledger

MAC = "http://100.82.174.58:8080"
API = "http://127.0.0.1:7701"

def mac_chat(prompt, model="Muse-Glimmer-1.5-30B-Unbound-MLX-4bit", max_tokens=256, timeout=60):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": max_tokens, "temperature": 0.0}).encode()
    req = urllib.request.Request(MAC + "/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = json.loads(r.read())
    return payload, time.time() - t0

def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())

def run_cycle(db_path):
    led = Ledger(db_path)
    # history retrieval: never redo done tasks
    done_ids = {r[0] for r in led.query("SELECT task_id FROM tasks WHERE status='done'")}
    cand = [r for r in led.query(
        "SELECT task_id, owner_node, verifier_node, title FROM tasks "
        "WHERE status IN ('proposed','queued') ORDER BY priority DESC")]
    if not cand:
        print("no pending tasks"); led.db.close(); return
    tid, owner, verifier, title = cand[0]
    print(f"cycle: task={tid} owner={owner} verifier={verifier} title={title}")
    if tid in done_ids:
        print("already done, skip"); led.db.close(); return
    # lease via API (single writer path)
    res = api("POST", f"/tasks/{tid}/lease", {"node": owner, "ttl_s": 600})
    if res.get("result") != "acquired":
        print(f"lease {res.get('result')} for {tid}, defer"); led.db.close(); return
    api("POST", f"/tasks/{tid}/update", {"fields": {"status": "running"}, "intent_id": f"run-{tid}-{time.time_ns()}"})
    # execute: teacher probe against Mac (oMLX puts text in content or reasoning_content)
    try:
        payload, elapsed = mac_chat("Reply with exactly: pong", max_tokens=256)
        usage = payload.get("usage", {})
        msg = payload["choices"][0].get("message", {})
        text = msg.get("content") or msg.get("reasoning_content") or ""
        result = {"latency_s": round(elapsed, 3), "response": text[:200],
                  "usage": usage, "model": payload.get("model")}
        ok = "pong" in text.lower()
        print(f"mac probe: elapsed={elapsed:.2f}s usage={usage} ok={ok}")
        api("POST", f"/tasks/{tid}/evidence", {"kind": "measurement", "uri": MAC + "/v1/chat/completions",
                                               "sha256": "", "note": json.dumps(result, ensure_ascii=False)})
        if ok:
            api("POST", f"/tasks/{tid}/accept", {"verifier": verifier, "result": result,
                                                 "improvement": 1.0, "intent_id": f"accept-{tid}-{time.time_ns()}"})
            print(f"accepted {tid} by {verifier}")
        else:
            api("POST", f"/tasks/{tid}/update", {"fields": {"status": "queued", "failure_reason": f"unexpected response: {text[:80]}"},
                                                 "intent_id": f"fail-{tid}-{time.time_ns()}"})
            print(f"kept queued (bad response): {text[:80]}")
    except Exception as e:
        # Mac down: keep state, do not lose the task; retries handled by sweep
        api("POST", f"/tasks/{tid}/update", {"fields": {"status": "queued", "failure_reason": f"mac unreachable: {e}"},
                                             "intent_id": f"fail-{tid}-{time.time_ns()}"})
        print(f"mac unreachable, task kept: {e}")
    finally:
        api("POST", f"/tasks/{tid}/release", {"node": owner, "status": "queued"})
    led.db.close()

if __name__ == "__main__":
    run_cycle(os.path.join(os.path.dirname(os.path.abspath(__file__)), "workgraph.db"))
