import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ledger import Ledger

def test_ledger(tmp_path):
    db = str(tmp_path / "wg.db")
    led = Ledger(db)
    # schema version
    assert led.query("SELECT value FROM meta WHERE key='schema_version'")[0][0] == "3"
    # nodes
    led.upsert_node("UL7", "coordinator", "100.78.110.79", gpu="")
    led.upsert_node("MacStudio", "teacher", "100.82.174.58", gpu="Apple Metal")
    led.upsert_node("ODA", "film", "100.84.67.17", gpu="CUDA")
    led.upsert_node("O87", "weights", "100.122.77.99", gpu="CUDA")
    led.upsert_node("Debian", "tools", "100.89.71.21", gpu="")
    led.heartbeat("UL7"); led.heartbeat("MacStudio")
    # tasks
    led.create_task(task_id="t_yedao_v5", title="夜渡 V5 H3/TELA 加工",
                    objective="將 V4 關鍵畫面提升為電影級影像", owner_node="ODA",
                    verifier_node="UL7", project_id="yedao",
                    success_criteria="4 鏡 H3 加工完成且影調一致", priority=80)
    led.create_task(task_id="t_o87_distill", title="O87 教師-學生蒸餾",
                    objective="用 Mac Muse 1.5 教師輸出校正學生權重", owner_node="O87",
                    verifier_node="MacStudio", project_id="weightlab", priority=70)
    # lease: acquire, second node held, renew, release
    assert led.acquire_lease("t_yedao_v5", "ODA", ttl_s=300) == "acquired"
    assert led.acquire_lease("t_yedao_v5", "Debian", ttl_s=300) == "held"
    assert led.renew_lease("t_yedao_v5", "ODA", ttl_s=300) == "renewed"
    assert led.renew_lease("t_yedao_v5", "Debian", ttl_s=300) == "not_holder"
    led.release_lease("t_yedao_v5", "ODA", new_status="queued")
    # idempotent update: same intent_id twice -> duplicate
    assert led.update_task("t_yedao_v5", {"status": "running"}, intent_id="intent-1") == "ok"
    assert led.update_task("t_yedao_v5", {"status": "running"}, intent_id="intent-1") == "duplicate"
    # evidence + audit chain
    eid = led.add_evidence("t_yedao_v5", "video", "D:/triad/Library/夜渡/v4/yedao_v4.mp4",
                           sha256="8f48a867eb395bd04b83b9f42d696533f7802b04c207e8ebb6b25cc0894d63f3")
    ok, msg = led.verify_audit_chain()
    assert ok, msg
    # lease expiry sweep: short ttl then sweep in future
    assert led.acquire_lease("t_o87_distill", "O87", ttl_s=1) == "acquired"
    rec = led.sweep_expired(now=time.time() + 2)
    assert rec == ["t_o87_distill"], rec
    assert led.query("SELECT status, retries FROM tasks WHERE task_id='t_o87_distill'")[0] == ("queued", 1)
    # backup
    dest = led.backup()
    assert os.path.exists(dest)
    # WAL mode
    assert led.query("PRAGMA journal_mode")[0][0].lower() == "wal"
    led.db.close()
    print("ALL LEDGER TESTS PASS")

if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        test_ledger(tmp)
