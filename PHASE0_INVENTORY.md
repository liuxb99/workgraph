# 五節點自主 AI 研究系統 — Phase 0 盤點（2026-12-29）

## 節點（Tailscale）

| 節點 | Tailscale IP | 狀態 | 角色 |
|---|---|---|---|
| UL7 | 100.78.110.79 | online | 中央協調（無獨立 GPU） |
| Mac Studio | 100.82.174.58 | active/direct | Muse 1.5 教師（oMLX） |
| ODA | 100.84.67.17 | online（11h 前見） | 電影製作 / TELA H3 |
| O87 | 100.122.77.99 | online | WeightLab / 權重校正 |
| Debian | 100.89.71.21 | online | TELA / ONE / 生圖生視頻 |

其餘 Tailscale 主機多為 offline（desktop-0btrqui 260d、desktop-7elckgo 2d 等），
非五節點正式成員，待確認是否退休。

## 能力盤點

- **Mac Muse 1.5 API**：EXISTS。`GET /v1/models` → `Muse-Glimmer-1.5-30B-Unbound-MLX-4bit`
  （oMLX，VLM，max_model_len 262144）。`POST /v1/chat/completions` 實測 0.84s，
  TTFT 0.34s，生成 41.2 tok/s。port 8080 TCP open；curl 在本機偶有空回應，
  以 raw socket 驗證正常。→ 需加重試/逾時/離線回退（UL7 保存狀態延遲決策）。
- **WorkGraph（D:/one）**：EXISTS。Go 實作 `internal/workgraph`：
  SQLite、BEGIN IMMEDIATE、busy_timeout、action 雜湊鏈審計、schema 遷移。
  `docs/workgraph/` 完整規格（ARCHITECTURE / DATA_MODEL / API_CLI / ACCEPTANCE）。
  → Phase 1 帳本沿用其設計（WAL、BEGIN IMMEDIATE、sha256 審計鏈），
  任務層新增租約/心跳/依賴/證據欄位。
- **Director（VideoCode）**：PARTIAL。`internal/director` 有 camera/story，
  無資源租約與 GPU 互斥實作；租約由 `D:/triad/scheduler/scheduler.py` 以
  lock 檔案管理（state.json + pid + heartbeat，單實例）。
- **Hermes Gateway**：EXISTS（UL7）。Telegram + api_server 已連線。
- **自主調度器**：EXISTS。`D:/triad/scheduler/scheduler.py`，tick 300s，
  2 rounds/tick，atomic state.json，rounds/r<N>/round.json，
  capability_ledger.json，Claude packet 每 5 輪。已達 round 636+。
  問題：每輪僅 1 秒（能力探測級），尚未實作真實創作閉環。
- **ONE**：EXISTS。`design render` PNG/SVG/PPTX、`design image` 30+ op、
  `design overlay` 透明圖層、`design anim` H3 多層骨架。
- **VideoCode**：EXISTS。`scene build`/`scene render`，1344×768/24fps，
  `--bgm cinematic`、`--music` 原生 AAC mux。
- **AudioCode**：EXISTS。`render tone`（數值→頻率）、`render mix`、`render pcm`。
  TTS 後端為 metadata（sherpa-onnx 未連結，Windows BLOCKED）。
- **H3 / TELA**：PARTIAL。本機僅 `D:/huxuan-202612/scripts/hx14_h3ref.py` 參考；
  ODA 應有正式 H3 服務，待 ODA 上線後盤點。
- **Git**：PARTIAL。`D:/triad` 各子專案獨立倉庫；未統一主線，待建立
  `workgraph` 倉庫並逐節點推送。

## 最小整合方案（Phase 1 已實作）

- `D:/triad/workgraph/ledger.py`：UL7 單寫入 SQLite（WAL、busy_timeout 5000）。
- 任務表：task_id/parent_id/project_id、目標、成功標準、owner/verifier、
  priority、budget、deps、hypothesis、params、model/weights/hardware/recipe、
  baseline/result/improvement、git_sha、evidence、failure/rollback/next_step、
  version、租約、heartbeat、retries。
- `leases` 表 + acquire/renew/release + `sweep_expired` 超時回收（retries+1）。
- `audit` 雜湊鏈（sha256-linked，verify_audit_chain）。
- `evidence` 表 + add_evidence。
- update_task 以 intent_id 冪等；backup() 保 last 5。
- 測試 `tests/test_ledger.py`：ALL PASS（租約競爭、held、renew、not_holder、
  冪等 duplicate、審計鏈、sweep 回收、backup、WAL）。

## 後續階段

- Phase 2：研究閉環 — 歷史檢索（ledger query）→ 假設 → 租約 → 執行 →
  測量 → 獨立驗收 → Git → 回寫帳本；無收益自動停止。
- Phase 3：研究價值評估（價值/成功率/可驗證性/成本/重複度）+ Muse 1.5
  提出假設但不繞過租約與驗收規則。
- Phase 4：交接協議（Task ID/來源/目標/輸入版本/輸出/驗收/租約/Git SHA/證據）。
- Phase 5：知識圖譜 — 先用 SQLite 關聯表（deps/evidence/audit 已就緒），
  不引新圖庫。
- Phase 6：統一監控 + 故障恢復（sweep + heartbeat + backup 已就緒）。
- Phase 7：分階段部署 — ① UL7 本機帳本 ✓ → ② 本機交易/租約/恢復測試 ✓ →
  ③ 測試節點接入（待：選 Debian 為首個測試節點）→ ④ 交接驗證 →
  ⑤ 斷線/重啟恢復 → ⑥ 逐步接入 Mac/ODA/O87/Debian → ⑦ 獨立驗收 +
  知識圖譜 → ⑧ 24h 自主研究驗收。
