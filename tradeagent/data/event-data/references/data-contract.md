# 資料契約

## 來源優先順序

月營收、重大訊息與財報彙總資料使用設定好的 TWSE／TPEx OpenAPI 端點。必須先把完整回應保存至 `raw_payloads`，才能使用解析後的紀錄。`raw_payloads` 每次抓取一列（`id`、`run_id`、`endpoint`、`fetched_at`、來源口徑的 `sha256` 不變），內文依內容雜湊只在 `raw_payload_contents` 存一份；一律以 `MarketDataDatabase.insert_raw_payload` 寫入、`read_raw_payload` 讀回，內容遺失或雜湊不符即失敗。新聞可以指出待調查的線索，但不得取代官方數值。

M0 來源健康檢查只能使用 `config/data_sources.json` 中的 `source_probes`。探測結果要記錄端點、HTTP 狀態、schema 欄位、資料日期、筆數、內容雜湊、延遲、交易池涵蓋率、缺漏代號與結構化錯誤。單次請求成功只能證明目前可以連線，不能證明長期穩定或具備歷史資料。

## 競賽交易池驗證

- 官方交易池的每一筆資料都必須得到 `tradable`、`not_tradable` 或 `universe_mismatch` 狀態。
- 代號存在且最新價格可用時為 `tradable`；代號存在但沒有可用價格時為 `not_tradable`；代號缺漏或市場來源無法使用時為 `universe_mismatch`。
- 可能的承接代號只能作為證據。未經競賽規則確認，不得修改官方交易池代號。
- 驗證結果要保存自己的交易池版本。只有該版本與快照交易池相符時，快照才能使用驗證結果。
- 驗證缺漏、過期、降級、失敗或不可用時，必須關閉正式快照閘門。

## 識別鍵與版本

- 月營收文件以來源、公司代號與營收期間識別。
- 重大訊息以來源、公司代號、發布日期與時間、條款及事實發生日識別。
- 財報以來源、公司代號、報表類型、業別、會計年度與季度識別；相同內容重抓不增加版本，更正內容才建立下一個版本。
- 相同 external ID 與內容雜湊視為重複資料。
- 既有 external ID 的內容雜湊改變時，建立下一個版本並連結 `supersedes_document_id`。

## 時間隔離

`published_at` 是來源發布時間；`available_at` 是第一次可驗證的取得時間。只有兩者都不晚於 `decision_cutoff` 時，快照才能納入該文件，並從合格版本中選擇最新版本。既有 `snapshot_documents` 關聯不可修改。

財報彙總端點的「出表日期」是官方資料內容／產製日期，不足以證明公司發布時間。財報的 `source_published_at` 因此可為 `null`，來源證據不得捏造 `published_at`；其 `content_as_of` 使用出表日期，且必須以實際 `available_at`／`fetched_at` 防止把今日回補資料放進舊快照。這些最新彙總端點不是正式歷史回測來源。

行情也是時間點資料。快照只能選擇實際 `fetched_at` 不晚於 `decision_cutoff` 的行情；`snapshot_prices` 要鎖定採用的代號、交易日、來源與原始 payload。之後的重新抓取不得改寫既有快照。

歷史端點目前提供的資料不能證明收集器在過去當時已經取得該資料。除非其他來源提供可稽核的歷史可得時間證據，否則必須保留實際取得時間。

## 來源證據與 D-Plan 交接

- 每筆快照行情與文件都要引用內部 `source_evidence_id`。
- `source_evidence` 記錄權威來源分類、公開 URL、內容截至時間、抓取時間、內容雜湊與原始 payload ID。
- 權威來源分類必須符合 D-Plan schema：`twse`、`tpex`、`taifex`、`mops`、`fininst`、`media`、`vendor` 或 `other`。
- 快照證據 ID 不是 D-Plan 的 `S1`／`S2` ID。確定性 D-Plan Builder 只能為報告實際引用的證據配置精簡送件 ID。
- Data Agent 不得建立市場觀點、推論鏈、決策或訂單。這些內容來自下游契約，而且必須保留證據引用。

## 數值欄位

月營收使用 TWD，`unit_multiplier=1000`。保留原始十進位文字，不得轉成二進位浮點數。空白、破折號或無法取得的值要保存為 SQL `NULL` 與 JSON `null`。

財報保留完整原始列與業別映射版本。一般業與異業僅在官方欄位明確為「營業收入」與「營業利益（損失）」時映射這兩個標準欄位；所有業別可獨立映射稅前淨利、本期淨利、基本每股盈餘與資產／負債／權益總額。未提供欄位保留 `not_reported`，不得用語意不同的金融業、保險業或證券期貨業欄位代填。金額使用設定檔明列的 TWD 千元倍率，基本每股盈餘使用元；衍生比率與單季換算不屬於此契約。

## 快照品質

預設快照要求官方交易池不可為空、具備版本相符且可用的交易池驗證，以及完整的最新交易日行情涵蓋。失敗項目要寫入 `quality_flags`、設定 `usable=false`，並停止策略執行。`--allow-missing-prices` 與 `--allow-unvalidated-universe` 只能用於明確的診斷或自動化測試。

## 交易狀態 Bundle

`TradingStatusRequest` 固定交易池、`decision_cutoff` 與帶時區的目標交易時段。來源回應先寫入既有 `raw_payloads`，再由欄位映射 Parser 產生 `TradingStatusRecord` 與 `TradingStatusSourceCoverage`。空回應只有在來源設定明確證明「完整現況」時才可標記完整；否則為失敗覆蓋。

`TradingStatusBundleValidator` 不查詢最新資料，而是從 bundle 內容重建 `TradabilityAssessment`。所有 `available_at`、`fetched_at` 與可證明的 `published_at` 都不得晚於 cutoff；限制衝突、未核准來源、缺少必要類別或未完成分頁輸出 `unknown`。`blocked` 表示已確認限制，`allowed` 只表示核准來源完整且沒有已知限制。Snapshot 的 `tradable_symbols`／`not_tradable_symbols` 計數不得轉成股票集合，正式決策須攜帶成對的 status bundle 與 assessment。
