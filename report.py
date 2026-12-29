"""30-minute Traditional Chinese progress report (Section 13).

Independent of Muse inference: pure ledger + API + tailscale + git.
Writes reports/report_YYYYMMDD_HHMM.md under D:/triad/workgraph.
"""
import json, os, subprocess, sys, urllib.request
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger import Ledger

def api(path):
    return json.loads(urllib.request.urlopen("http://127.0.0.1:7701" + path, timeout=10).read())

def main():
    base = os.path.dirname(os.path.abspath(__file__))
    led = Ledger(os.path.join(base, "workgraph.db"))
    lines = [f"# 五節點自主研究進度報告 {datetime.now().strftime('%Y-%m-%d %H:%M')}", "", "## 五節點在線狀態"]
    try:
        mon = api("/monitor")
    except Exception as e:
        mon = {"nodes": [], "task_counts": {}, "active_leases": []}
        lines.append(f"- API /monitor 失敗: {e}")
    tasks = led.query("SELECT task_id, owner_node, verifier_node, status, priority, title FROM tasks ORDER BY priority DESC")
    evidence = led.query("SELECT task_id, kind, uri FROM evidence")
    done = led.query("SELECT task_id FROM tasks WHERE status='done'")
    try:
        ts = subprocess.run(["tailscale", "status"], capture_output=True, text=True, timeout=10).stdout
    except Exception as e:
        ts = f"(tailscale status 失敗: {e})"
    try:
        git_log = subprocess.run(["C:/Program Files/Git/bin/git.exe", "log", "--oneline", "-5"],
                                 cwd=base, capture_output=True, text=True).stdout
    except Exception as e:
        git_log = f"(git 失敗: {e})"
    audit_ok, _ = led.verify_audit_chain()
    lines = [
        f"# 五節點自主研究進度報告 {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "## 五節點在線狀態",
    ]
    for n in mon.get("nodes", []):
        lines.append(f"- {n['node_id']}: {n['state']} (heartbeat_source={n['heartbeat_source']}, "
                     f"age={n['heartbeat_age_s']}s, last={n['last_heartbeat']}, fail_reason={n.get('fail_reason','')})")
    lines += ["", "## 任務狀態", "- 任務計數: " + json.dumps(mon["task_counts"], ensure_ascii=False),
              "- 活躍租約: " + json.dumps(mon["active_leases"], ensure_ascii=False)]
    for t in tasks:
        lines.append(f"- {t[0]} | {t[1]} → 驗收 {t[2]} | {t[3]} | P{t[4]} | {t[5]}")
    lines += ["", "## 本輪成果", f"- 獨立驗收通過（done）: {len(done)} 項",
              f"- 證據記錄: {len(evidence)} 項",
              f"- 審計鏈: {'通過' if audit_ok else '失敗'}",
              f"- 24 小時驗收目標: 需 ≥4 項 done，證據完整率 100%，受保護服務中斷 0 次",
              "", "## Git", git_log.strip() or "(無)",
              "", "## Tailscale", ts.strip()[:2000],
              "", "## 失敗及阻塞", "- (見帳本 failure_reason 欄位)",
              "", "## 下一步", "- Phase 3：研究價值評估（價值/成功率/可驗證性/成本/重複度）",
              "- Phase 4：跨節點交接 O87 → Mac → O87、ODA → Debian → ODA",
              "- Phase 5：知識圖譜（deps/evidence/audit 關聯已在）",
              "- Phase 6：五節點統一監控 + 故障恢復（sweep/heartbeat/backup 已在）",
              "- Phase 7：逐步接入 Mac/ODA/O87/Debian，啟動 24 小時自主研究驗收"]
    outdir = os.path.join(base, "reports")
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, "report_" + datetime.now().strftime("%Y%m%d_%H%M") + ".md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    led.db.close()
    print(path)

if __name__ == "__main__":
    main()
