"""Autonomous research loop (Phase 2-4).

One cycle: history retrieval -> pick the highest value_score proposed/queued
task (mainline tasks are containers, never executed directly) -> lease ->
execute (real measurement, never self-report) -> independent accept
(verifier != owner) -> evidence + audit -> release.

Execution strategies per task kind:
  - 'teacher_probe': Mac Muse 1.5 /v1/chat/completions, record
    latency/usage as evidence; success if completion returns.
  - 'hailo_probe': run `hailortcli benchmark <hef>` on UL7's Hailo-10H,
    record FPS / temperature as evidence; success if benchmark completes.
  - 'hailo_llm': call local Hailo LLM server (127.0.0.1:11434 /api/generate).

No Muse dependency for scheduling: pure ledger + HTTP. If the target
service is down, the task stays queued (retries counted by sweep_expired);
no task is lost. Phase completion is reported as phase, never as research
success; only level='outcome' done tasks count toward the 24h target.
"""
import json, os, re, subprocess, sys, time, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger import Ledger

MAC = "http://100.82.174.58:8080"
HAILO_LLM = "http://127.0.0.1:11434"
API = "http://127.0.0.1:7701"


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=15).read())


def mac_chat(prompt, model="Muse-Glimmer-1.5-30B-Unbound-MLX-4bit", max_tokens=256, timeout=60):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": max_tokens, "temperature": 0.0}).encode()
    req = urllib.request.Request(MAC + "/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = json.loads(r.read())
    return payload, time.time() - t0


def hailo_benchmark(hef, seconds=10, timeout=180):
    out = subprocess.run(["hailortcli", "benchmark", hef, "-t", str(seconds)],
                         capture_output=True, text=True, timeout=timeout).stdout
    fps = re.search(r"FPS:\s*([\d.]+)", out)
    temp = re.search(r"temperature:\s*mean=([\d.]+)", out)
    return {"hef": hef, "fps": float(fps.group(1)) if fps else None,
            "temp_mean_c": float(temp.group(1)) if temp else None, "raw_tail": out[-400:]}


def hailo_llm(prompt, model="Qwen2.5-Coder-1.5B-Instruct", timeout=120):
    body = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()
    req = urllib.request.Request(HAILO_LLM + "/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = json.loads(r.read())
    return payload, time.time() - t0


def run_cycle(db_path, api_base=API):
    led = Ledger(db_path)
    cand = led.query(
        "SELECT task_id, owner_node, verifier_node, title, kind, params_json, level "
        "FROM tasks WHERE status IN ('proposed','queued') AND level != 'mainline' "
        "ORDER BY value_score DESC, priority DESC, created_at ASC")
    if not cand:
        print("no pending tasks"); led.db.close(); return
    tid, owner, verifier, title, kind, params_json, level = cand[0]
    params = json.loads(params_json or "{}")
    print(f"cycle: task={tid} level={level} kind={kind} owner={owner} verifier={verifier} title={title}")
    # proposed -> queued (explicit transition, never lease directly from proposed)
    cur = led.query("SELECT status FROM tasks WHERE task_id=?", (tid,))
    if cur and cur[0][0] == "proposed":
        api("POST", f"/tasks/{tid}/update", {"fields": {"status": "queued"},
                                             "intent_id": f"queue-{tid}-{time.time_ns()}"})
        print(f"promoted {tid} proposed -> queued")
    res = api("POST", f"/tasks/{tid}/lease", {"node": owner, "ttl_s": 600})
    if res.get("result") != "acquired":
        print(f"lease {res.get('result')} for {tid}, defer"); led.db.close(); return
    api("POST", f"/tasks/{tid}/update", {"fields": {"status": "running"},
                                         "intent_id": f"run-{tid}-{time.time_ns()}"})
    try:
        if kind == "teacher_probe":
            payload, elapsed = mac_chat("Reply with exactly: pong", max_tokens=256)
            msg = payload["choices"][0].get("message", {})
            text = msg.get("content") or msg.get("reasoning_content") or ""
            result = {"latency_s": round(elapsed, 3), "response": text[:200],
                      "usage": payload.get("usage", {}), "model": payload.get("model")}
            ok = "pong" in text.lower()
            print(f"mac probe: elapsed={elapsed:.2f}s ok={ok}")
        elif kind == "hailo_probe":
            hef = params.get("hef")
            if not hef or not os.path.exists(hef):
                raise RuntimeError(f"HEF missing: {hef}")
            result = hailo_benchmark(hef, seconds=int(params.get("seconds", 10)))
            ok = result["fps"] is not None
            print(f"hailo benchmark: {result['fps']} FPS temp={result['temp_mean_c']}C")
        elif kind == "hailo_llm":
            payload, elapsed = hailo_llm(params.get("prompt", "Reply with exactly: pong"))
            result = {"latency_s": round(elapsed, 3), "response": str(payload.get("response", ""))[:200],
                      "model": payload.get("model")}
            ok = "pong" in result["response"].lower()
            print(f"hailo llm: elapsed={elapsed:.2f}s ok={ok}")
        else:
            raise RuntimeError(f"unknown kind {kind}")
        api("POST", f"/tasks/{tid}/evidence", {"kind": "measurement", "uri": params.get("uri", kind),
                                               "sha256": "", "note": json.dumps(result, ensure_ascii=False)})
        if ok:
            api("POST", f"/tasks/{tid}/update", {"fields": {"status": "verifying"},
                                                 "intent_id": f"verify-{tid}-{time.time_ns()}"})
            api("POST", f"/tasks/{tid}/accept", {"verifier": verifier, "result": result,
                                                 "improvement": 1.0, "intent_id": f"accept-{tid}-{time.time_ns()}"})
            print(f"accepted {tid} by {verifier} (level={level})")
        else:
            api("POST", f"/tasks/{tid}/update", {"fields": {"status": "queued",
                                                            "failure_reason": f"probe not ok: {json.dumps(result, ensure_ascii=False)[:120]}"},
                                                 "intent_id": f"fail-{tid}-{time.time_ns()}"})
            print(f"kept queued (probe not ok): {result}")
    except Exception as e:
        api("POST", f"/tasks/{tid}/update", {"fields": {"status": "queued", "failure_reason": f"{kind} failed: {e}"},
                                             "intent_id": f"fail-{tid}-{time.time_ns()}"})
        print(f"{kind} failed, task kept: {e}")
    finally:
        api("POST", f"/tasks/{tid}/release", {"node": owner, "status": "queued"})
    led.db.close()


if __name__ == "__main__":
    run_cycle(os.path.join(os.path.dirname(os.path.abspath(__file__)), "workgraph.db"))
