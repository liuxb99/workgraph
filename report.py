"""AgentGoWork-authoritative 30-min report (replaces local WorkGraph ledger).

Source of truth: origin/main sandbox/state.json (fetch first). Old WorkGraph
SQLite/API data is historical only, never merged into new done counts.
Done requires: real 40-hex commit, evidence retrievable at <commit>:<uri>
from evidence.source_repo, recomputed sha256 match, verifier != owner and
qc == PASS (self-review does not count as independent).
Node mapping: MacStudio (tailscale cyliu99mac-studio) -> Mac.
Reachability / service / worker heartbeat / task progress shown separately;
missing or expired heartbeat -> STALE/UNKNOWN, never asserted OFFLINE.
"""
import hashlib, json, os, subprocess, sys, time
from datetime import datetime

GIT = "C:/Program Files/Git/bin/git.exe"
AGW = "D:/AgentGoWork"
WORKGRAPH = "D:/triad/workgraph"
REPORTS = os.path.join(WORKGRAPH, "reports")
PREV = os.path.join(REPORTS, "_prev_state.json")


def git(repo, *args, check=False):
    r = subprocess.run([GIT, "-C", repo, *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {args}: {r.stderr}")
    return r


def remote_state():
    git(AGW, "fetch", "origin", "main")
    out = git(AGW, "show", "origin/main:sandbox/state.json")
    return json.loads(out.stdout)


def evidence_ok(t):
    """Return (ok, detail) for a task in verifying/done."""
    ev = t.get("evidence") or {}
    commit, uri, want = t.get("commit"), ev.get("uri"), ev.get("sha256")
    if not commit or len(commit) != 40 or not uri or not want or len(want) != 64:
        return False, "missing/invalid commit or evidence sha256"
    repo = ev.get("source_repo") or "liuxb99/workgraph"
    local = {"liuxb99/workgraph": WORKGRAPH}.get(repo)
    if not local:
        return False, f"source_repo {repo} has no local clone"
    r = git(local, "show", f"{commit}:{uri}")
    if r.returncode != 0:
        return False, f"evidence not retrievable at {commit}:{uri}"
    got = hashlib.sha256(r.stdout.encode()).hexdigest()
    return got == want, f"sha256 {got[:12]}.. {'match' if got == want else 'MISMATCH'} ({repo}:{uri})"


def node_health():
    """Separate dimensions. Heartbeat: none published by AgentGoWork yet."""
    health = {}
    try:
        ts = subprocess.run(["tailscale", "status"], capture_output=True, text=True).stdout
    except Exception:
        ts = ""
    mapping = {"cyliu99mac-studio": "Mac", "desktop-ul7v2vv": "UL7",
               "desktop-58rhj07": "ODA", "debian": "Debian", "debian-1": "Debian"}
    for line in ts.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] in mapping:
            name = mapping[parts[1]]
            h = health.setdefault(name, {})
            h["reachable"] = "offline" not in line
            h["tailscale"] = "active" if "active" in line else "seen (not active)"
    for n in ("UL7", "ODA", "O87", "Mac", "Debian"):
        h = health.setdefault(n, {})
        h.setdefault("reachable", "UNKNOWN")
        h["service"] = "UNKNOWN"
        h["heartbeat"] = "UNKNOWN"
        h["task_progress"] = "UNKNOWN"
    return health


def main():
    now = datetime.now().strftime("%Y%m%d_%H%M")
    st = remote_state()
    tasks = st.get("tasks", {})
    health = node_health()
    for t in tasks.values():
        h = health.setdefault(t["owner"], {})
        h["task_progress"] = f"{t['status']}"
    for n in health:
        if health[n].get("task_progress") == "UNKNOWN":
            health[n]["task_progress"] = "no active task"
    details = {}
    for tid, t in tasks.items():
        if t["status"] in ("verifying", "done"):
            ok, detail = evidence_ok(t)
            independent = t["status"] == "done" and t.get("qc") == "PASS" \
                and t.get("verifier") and t["verifier"] != t["owner"] and ok
            details[tid] = {"evidence_ok": ok, "detail": detail,
                            "independent_pass": independent,
                            "self_review": t.get("verifier") == t["owner"]}
    prev = {}
    if os.path.exists(PREV):
        try:
            prev = json.load(open(PREV, encoding="utf-8")).get("tasks", {})
        except Exception:
            prev = {}
    delta = []
    for tid, t in tasks.items():
        p = prev.get(tid)
        if not p or p.get("status") != t["status"] or p.get("qc") != t.get("qc"):
            delta.append(f"{tid}: {p.get('status') if p else 'new'} -> {t['status']} "
                         f"commit={str(t.get('commit'))[:8]} qc={t.get('qc')}")
    json.dump({"tasks": tasks}, open(PREV, "w", encoding="utf-8"), indent=1)
    hist = ""
    try:
        import sqlite3
        conn = sqlite3.connect(f"file:{WORKGRAPH}/workgraph.db?mode=ro", uri=True)
        rows = conn.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status").fetchall()
        hist = "歷史 WorkGraph(SQLite, 不計入): " + ", ".join(f"{s}={c}" for s, c in rows)
    except Exception as e:
        hist = f"歷史 WorkGraph(SQLite): unreadable ({e})"
    lines = []
    lines.append(f"# AgentGoWork 報告 {now}（來源: origin/main sandbox/state.json）")
    lines.append("## 節點（MacStudio->Mac 映射；心跳缺失=UNKNOWN 不宣稱 OFFLINE）")
    for n, h in sorted(health.items()):
        lines.append(f"- {n}: reachable={h.get('reachable')} service={h.get('service')} "
                     f"heartbeat={h.get('heartbeat')} progress={h.get('task_progress')}")
    lines.append("## 任務驗收（done 需 commit+證據+SHA256+獨立審查）")
    for tid, t in sorted(tasks.items()):
        d = details.get(tid)
        if d:
            lines.append(f"- {tid}: {t['status']} owner={t['owner']} verifier={t['verifier']} "
                         f"commit={str(t.get('commit'))[:8]} evidence_ok={d['evidence_ok']} "
                         f"independent_pass={d['independent_pass']} self_review={d['self_review']} "
                         f"[{d['detail']}]")
        else:
            lines.append(f"- {tid}: {t['status']} owner={t['owner']} verifier={t['verifier']}")
    lines.append("## 驗收口徑提醒")
    lines.append("- MobileNet benchmark (agw-ul7-hailo-benchmark) != ONE baseline (agw-one-qc-baseline, 待 Mac 獨立審查)")
    lines.append("- CPU 抽幀/frame-diff (agw-tela-video-qc, agw-oda-video-qc-2) = 接入測試, != TELA 畫質驗收")
    lines.append(f"## 本次新增變化: {len(delta)}")
    for d in delta:
        lines.append(f"- {d}")
    lines.append(hist)
    os.makedirs(REPORTS, exist_ok=True)
    path = os.path.join(REPORTS, f"report_{now}.md")
    open(path, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    ind = sum(1 for d in details.values() if d["independent_pass"])
    summary = (f"UL7|AgentGoWork|delta={len(delta)}|independent_done={ind}|"
               f"verifying={sum(1 for t in tasks.values() if t['status']=='verifying')}|"
               f"queued={sum(1 for t in tasks.values() if t['status']=='queued')}||"
               f"變化: {'; '.join(delta[:3]) if delta else '無'}")
    print(summary[:300])
    print(f"report: {path}")


if __name__ == "__main__":
    main()
