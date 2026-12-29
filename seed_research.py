"""Seed real research into WorkGraph: mainlines -> phase tasks -> experiments.

Imports existing work instead of rebuilding:
  - Hailo-10H project D:/AI-Hailo (Stages 1-4): mobilenet_v1.hef,
    Qwen2.5-Coder-1.5B-Instruct.hef (GenAI), Rust LLM server :11434.
  - Mac Muse 1.5 teacher API.
  - O87 WeightLab distillation, ODA film pipeline, ONE fidelity.

Value scores use Ledger.compute_value_score: params value/frequency/
verifiability/cost (0..1). Mainline tasks are containers (never leased).
Phase tasks carry hypotheses; experiments carry measurable kinds.
"""
import json, os, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ledger import Ledger, now_iso

API = "http://127.0.0.1:7701"

def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=10).read())

def vs(led, **params):
    return Ledger.compute_value_score(params)

def main():
    led = Ledger(os.path.join(os.path.dirname(os.path.abspath(__file__)), "workgraph.db"))
    # --- mainlines ---
    mainlines = [
        ("ml_hailo", "Hailo-10H 高價值應用研究主線", "UL7", "MacStudio"),
        ("ml_five_node", "五節點自主研究管理系統", "UL7", "MacStudio"),
        ("ml_yedao", "《夜渡》電影級短片", "ODA", "UL7"),
        ("ml_weightlab", "O87 WeightLab 蒸餾研究", "O87", "MacStudio"),
        ("ml_one", "ONE 原生圖像/文件保真", "ODA", "UL7"),
    ]
    for tid, title, owner, verifier in mainlines:
        try:
            led.create_task(task_id=tid, title=title, owner_node=owner, verifier_node=verifier,
                            project_id="five-node", level="mainline", priority=90,
                            hypothesis="五節點協作可持續產生可獨立驗收的成果")
            print("mainline", tid)
        except Exception as e:
            print("mainline skip", tid, e)
    # --- Hailo phase tasks R1-R8 ---
    phases = [
        ("hailo_r1_video_qc", "R1 影片自動品質審查", "UL7", "MacStudio",
         "Hailo-10H 可以低功耗批次辨識鬼影/融化/肢體異常，實測 FPS 與缺陷檢出率",
         {"value": 0.9, "frequency": 0.9, "verifiability": 0.8, "cost": 0.4},
         "缺檢測 HEF（YOLO/segmentation）；現有僅 mobilenet_v1 與 Qwen GenAI"),
        ("hailo_r2_pose", "R2 骨架與動作辨識", "UL7", "MacStudio",
         "Hailo Pose 前處理可轉移至 UL7，實測多人骨架精度與 TELA H3 對比",
         {"value": 0.8, "frequency": 0.7, "verifiability": 0.8, "cost": 0.4},
         "缺 pose HEF；需與 TELA H3 Pose 介面對接"),
        ("hailo_r3_one_imaging", "R3 ONE 原生圖像加工加速", "UL7", "ODA",
         "去背/分割/深度/超解析 HEF 可接入 ONE，批次圖像加工實測延遲",
         {"value": 0.8, "frequency": 0.8, "verifiability": 0.8, "cost": 0.4},
         "缺分割/深度 HEF；不得破壞 ONE DWG/PDF 保真"),
        ("hailo_r4_doc_recog", "R4 工程文件與圖紙辨識", "UL7", "ODA",
         "OCR/繁中/表格/尺寸標註 HEF 可輔助 ONE，結果僅作輔助不改原始文件",
         {"value": 0.8, "frequency": 0.8, "verifiability": 0.7, "cost": 0.5},
         "缺 OCR HEF；繁中字庫待驗證"),
        ("hailo_r5_multimodal_kb", "R5 WorkGraph 多模態知識庫", "UL7", "MacStudio",
         "圖像/文字向量化 HEF 可建低功耗語義索引，實測查詢延遲與召回率",
         {"value": 0.7, "frequency": 0.6, "verifiability": 0.7, "cost": 0.5},
         "缺 embedding HEF"),
        ("hailo_r6_small_llm", "R6 本地小型 LLM/VLM/Whisper", "UL7", "MacStudio",
         "Qwen2.5-Coder-1.5B HEF 已有；驗證指令分類/路由/字幕輔助延遲與正確率",
         {"value": 0.8, "frequency": 0.8, "verifiability": 0.8, "cost": 0.3},
         "Qwen GenAI HEF 已在 D:/AI-Hailo/Stage2/models；服務 :11434 待確認"),
        ("hailo_r7_compiler", "R7 Hailo Dataflow Compiler / INT4-INT8 研究", "UL7", "O87",
         "Hailo Dataflow Compiler 量化與算子限制可與 O87 WeightLab 協作對比",
         {"value": 0.7, "frequency": 0.4, "verifiability": 0.8, "cost": 0.5},
         "需 Linux 編譯工具鏈（Windows 原生僅 HailoRT）"),
        ("hailo_r8_engine", "R8 通用 Hailo 推理引擎", "UL7", "MacStudio",
         "原生 C/Rust/Go HailoRT 服務：統一模型管理、推理 API、批次、租約、錯誤恢復",
         {"value": 0.9, "frequency": 0.9, "verifiability": 0.8, "cost": 0.5},
         "Stage3 有 C 實驗；需整合為單一服務並與 Director/ONE/TELA 對接"),
    ]
    for tid, title, owner, verifier, hyp, params, note in phases:
        try:
            led.create_task(task_id=tid, title=title, owner_node=owner, verifier_node=verifier,
                            project_id="hailo-10h", parent_id="ml_hailo", level="phase",
                            hypothesis=hyp, params=params, priority=60,
                            value_score=vs(led, **params), kind="research")
            print("phase", tid, "value_score", vs(led, **params))
        except Exception as e:
            print("phase skip", tid, e)
    # --- experiments (measurable now) ---
    exps = [
        ("exp_hailo_mobilenet_bench", "Hailo-10H mobilenet_v1.hef 真機基準", "UL7", "MacStudio", "ml_hailo",
         {"hef": "D:/AI-Hailo/Stage1/hailo_model_zoo/mobilenet_v1.hef", "seconds": 10,
          "value": 0.6, "frequency": 0.8, "verifiability": 1.0, "cost": 0.1}, "hailo_probe", 80),
        ("exp_hailo_qwen_parse", "Qwen2.5-Coder-1.5B HEF 結構解析", "UL7", "MacStudio", "ml_hailo",
         {"hef": "D:/AI-Hailo/Stage2/models/Qwen2.5-Coder-1.5B-Instruct.hef", "seconds": 5,
          "value": 0.6, "frequency": 0.5, "verifiability": 1.0, "cost": 0.2}, "hailo_probe", 70),
    ]
    for tid, title, owner, verifier, parent, params, kind, prio in exps:
        try:
            led.create_task(task_id=tid, title=title, owner_node=owner, verifier_node=verifier,
                            project_id="hailo-10h", parent_id=parent, level="experiment",
                            hypothesis="真機實測可量化 Hailo-10H 推理能力（FPS/溫度）",
                            params=params, priority=prio, value_score=vs(led, **params), kind=kind)
            print("experiment", tid)
        except Exception as e:
            print("experiment skip", tid, e)
    # --- knowledge graph links ---
    links = [
        ("task", "hailo_r1_video_qc", "task", "ml_hailo", "part_of", "R1 belongs to Hailo mainline"),
        ("task", "hailo_r6_small_llm", "task", "ml_hailo", "part_of", ""),
        ("task", "hailo_r7_compiler", "task", "ml_weightlab", "collaborates_with", "INT4/INT8 vs WeightLab distillation"),
        ("task", "exp_hailo_mobilenet_bench", "task", "hailo_r8_engine", "supports", "baseline FPS for engine design"),
        ("task", "exp_hailo_qwen_parse", "task", "hailo_r6_small_llm", "supports", "GenAI HEF structure verified"),
        ("task", "hailo_r3_one_imaging", "task", "ml_one", "supports", "ONE imaging pipeline"),
        ("task", "hailo_r4_doc_recog", "task", "ml_one", "supports", "ONE document recognition"),
    ]
    for ft, fi, tt, ti, rel, note in links:
        try:
            led.add_link(ft, fi, tt, ti, rel, note); print("link", fi, "->", ti, rel)
        except Exception as e:
            print("link skip", fi, e)
    led.db.close()
    print("seed done")

if __name__ == "__main__":
    main()
