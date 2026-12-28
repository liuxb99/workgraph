# 五節點自主 AI 研究系統架構（UL7 協調中心）

日期：2026-12-29　主控：UL7（Windows 11，無獨立 GPU）

## 1. 節點分工

| 節點 | Tailscale | 角色 | GPU |
|---|---|---|---|
| UL7 | 100.78.110.79 | 中央協調、WorkGraph 唯一寫入者、監控、報告、知識中心 | 無（CPU only） |
| Mac Studio | 100.82.174.58 | Muse 1.5 教師推理（oMLX，MLX 4bit）、Strata、H3 Metal | Apple Metal |
| ODA | 100.84.67.17 | 電影製作：TELA H3、ONE、VideoCode、AudioCode | CUDA |
| O87 | 100.122.77.99 | WeightLab：權重校正、教師-學生蒸餾、量化權重恢復 | CUDA |
| Debian | 100.89.71.21 | 原生工具與素材：TELA、ONE、Pose 骨架、多人動作 | CUDA |

UL7 只負責協調，不接管其他節點的本地 GPU 執行權；不中斷任何受保護服務
（Strata、Hermes Gateway、Director、RDC、Tailscale、ChatGPT）。

## 2. Mac 教師 API 實測（2026-12-29）

- `GET /v1/models` → `Muse-Glimmer-1.5-30B-Unbound-MLX-4bit`（oMLX，VLM，max_model_len 262144）
- `POST /v1/chat/completions`（max_tokens 256）實測：elapsed 4.12–4.20s，
  TTFT 0.52–0.62s，generation 13.8 tok/s，prompt 157 tokens（cached 155）
- 注意：oMLX 回應文字在 `message.content` 或 `message.reasoning_content`；
  max_tokens 太小（32）時被 reasoning 吃光，content 缺失。
- API 不保證永遠在線：loop 失敗時任務保持 queued、retries 由 sweep 遞增，
  不丟失、不重複認領。

## 3. WorkGraph 帳本（`ledger.py`）

- UL7 單寫入 SQLite：WAL、`BEGIN IMMEDIATE`、busy_timeout 5000、
  `check_same_thread=False` + threading.Lock 序列化。
- 任務欄位：task_id/parent_id/project_id、目標、成功標準、負責/驗收節點、
  priority、deps、budget、status、retries、hypothesis、params、model、
  weights、hardware、recipe、baseline/result/improvement、git_sha、
  failure_reason、rollback、next_step、lease（node/expires）、version。
- 冪等：(task_id, version) 唯一；intent_id 唯一（重複提交回傳 `deduped`）。
- 租約：acquire（僅 proposed/queued；已有未過期租約 → `held`）、renew、
  release（不覆蓋 done）、sweep_expired（過期回收，retries+1）。
- 心跳：nodes 表 last_heartbeat；monitor 依 now−last_heartbeat 判斷
  online（<120s）/stale/unknown。
- 審計：append-only，sha256 鏈（prev_hash → hash），`verify_audit_chain()`。
- Schema：meta 表存 schema_version，ordered migrations（v1）。
- 備份：sqlite backup API，保留最後 5 個 `workgraph.db.bak_<ts>`。
- 證據：evidence 表（kind/uri/sha256/note）與任務關聯；獨立驗收要求
  verifier != owner，accept 寫 result/improvement 並設 status=done。

## 4. 調度 API（`api.py`，stdlib ThreadingHTTPServer，port 7701）

- `GET /health`、 `GET /monitor`（節點/任務計數/活躍租約/審計）
- `POST /nodes/{id}/heartbeat`
- `POST /tasks`（建任務，冪等 intent_id）
- `POST /tasks/{id}/lease|renew|release|update|evidence|accept`
- `GET /tasks?status=&owner_node=`
- `POST /sweep`、 `POST /backup`

## 5. 研究閉環（`loop.py`）

歷史檢索（done 集合去重）→ 最高 priority 的 proposed/queued 任務 →
租約 → 執行（Mac 教師探測，實測 latency/TTFT/tokens 為證據）→
獨立驗收（verifier != owner）→ 證據 + 審計 → 釋放。
無任務時低資源等待（print "no pending tasks"，不製造無價值任務）。

## 6. 知識圖譜（Phase 5，SQLite 關聯表）

- 任務依賴：tasks.deps_json；假設-實驗：hypothesis + params_json；
- 實驗-結果證據：evidence 表；缺陷-修復：failure_reason → next_step；
- Git-功能：tasks.git_sha；模型/權重/配方/硬體：model/weights/hardware/recipe；
- 成果-後續引用：parent_id + evidence 關聯。
暫不引入新圖資料庫。

## 7. 監控與定時報告（`report.py`）

- 心跳：cron `workgraph-loop-5min`（每 5 分鐘一輪 loop + monitor 摘要）
- 報告：cron `workgraph-report-30min`（每 30 分鐘繁中報告，獨立於 Muse 推理）
- 報告含：五節點狀態、各節點任務、本輪成果、實測數據、Git SHA、
  失敗/阻塞、下一步。報告寫入 `reports/report_*.md`。

## 8. 24 小時驗收目標（不得虛報通過）

- [ ] ≥4 項獨立驗收通過的有效成果
- [ ] 正式成果證據完整率 100%
- [ ] 受保護服務意外中斷 0 次
- [ ] 已知無效實驗無意義重試 0 次
- [ ] 正式 Git 成果可追溯率 100%
- [ ] 人工介入 ≤1 次
- [ ] UL7 協調服務重啟後可恢復任務
- [ ] Mac Muse 1.5 暫時不可用時不丟失任務
- [ ] 不重複執行已完成工作

## 9. Git 與安全規則

- 先檢查正確倉庫與遠端，再提交推送；禁止強制推送、覆蓋、洩漏 GH_TOKEN。
- 不下載新模型；不重新優化已凍結的 Mac H3 Streaming v1.0；
  不降低 ONE DWG/PDF 保真標準。
- 不可逆刪除、額外付費、公開發布、權限擴大：先取得使用者批准。

## 10. 現況（2026-12-29 07:42）

- Phase 0 盤點完成（PHASE0_INVENTORY.md）。
- Phase 1 帳本 + 測試 ALL PASS；Phase 2 API 全端點驗證通過。
- loop 實測：t_yedao_v5（ODA→UL7 驗收）、t_o87_distill（O87→MacStudio 驗收）
  均經租約 → Mac 實測 → 獨立驗收 → done，審計鏈 ok，證據 4 項。
- Git：liuxb99/workgraph（master），已推送。
- 待做：Phase 3 價值評估（實作於 loop 選題）、Phase 4 跨節點交接
  （O87→Mac→O87、ODA→Debian→ODA）、Phase 6 五節點 GPU 資訊接入、
  Phase 7 逐步接入後啟動 24 小時自主研究驗收。
