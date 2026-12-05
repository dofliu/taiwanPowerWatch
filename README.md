# 台灣電力情報站 · Taiwan Power Watch

台灣**全能源別**即時電力資訊：燃氣、燃煤、核能、汽電共生、風力、太陽能、水力、抽蓄、燃油、儲能、
其他再生能源——即時發電結構、各能源別出力與全國備轉容量率，資料全部來自政府公開資料 API。

- Web 版：`https://dofliu.github.io/taiwanPowerWatch/`
- Android App：Capacitor 打包（見下方「建置 App」）

姊妹專案：[風電風情 windfarmTaiwan](https://github.com/dofliu/windfarmTaiwan)（逐風場深度資訊，維持獨立運作）。
本專案沿用其已實測驗證的資料管線模式（scraper → JSON → 靜態前端）與誠實原則。

## 架構

```
GitHub Actions (每 15 分 cron) ── taipower_power_scraper.py ──► docs/*.json ──┐
                                                                              ├─► commit 回 repo
GitHub Pages 服務 docs/：index.html + JSON ◄──────────────────────────────────┘
Web：同網域 fetch ／ Android App(Capacitor)：fetch Pages 絕對網址(Pages 回應 CORS *)
```

## 檔案

- `taipower_power_scraper.py` — 抓台電 genary（含**全部**機組），依機組類型分組彙總；
  同時抓電力供需（備轉容量率，主要來源被 WAF 擋時退每日備援並誠實標示）；
  另彙整**長期每日摘要**（單日平均/最大＋各能源別平均，永久累積，沿用風電風情的存檔模式）
- `docs/index.html` — 行動優先前端（發電結構堆疊條、各能源別卡片＋24h 趨勢、備轉燈號、
  **發電趨勢圖**：近 24 時／近 7 天／全部（每日），可切換總發電或任一能源別；
  App 內另有**供電警戒通知開關**，網頁版自動隱藏）
- `docs/power_realtime.json` — 即時各能源別彙總＋原始機組類型對照（透明可校準）
- `docs/power_history.json` — 滾動 7 天歷史
- `docs/power_daily.json` — 長期每日摘要（趨勢圖「全部」範圍的資料來源，舊日期永久保留）
- `docs/grid_status.json` — 電力供需
- `docs/runners/alert.js` — 背景警戒通知 runner（Capacitor Background Runner，約每 30 分
  背景檢查備轉容量率，「惡化進入」警戒（<6%）或限電（<3%）時發本地通知一次，恢復不打擾；
  每日備援資料會在通知註明「非即時」）。**背景通知需實機驗證**，各廠牌省電策略可能影響觸發頻率
- `assets/` — App 圖示（1024）與啟動畫面（2732）原始圖，CI 建置時由 `@capacitor/assets`
  產生全部密度與 adaptive icon
- `capacitor.config.json` / `package.json` — Capacitor v8 App 設定（webDir 指向 docs/）
- `.github/workflows/scrape.yml` — 每 15 分鐘資料更新。未設定變數時跑在 `ubuntu-latest`；
  repository variable `TAIPOWER_RUNS_ON` = `["self-hosted","linux","taipower"]` 時改走台灣的 runner
  （與 [windfarmTaiwan](https://github.com/dofliu/windfarmTaiwan) 同一組標籤，見下方說明）
- `.github/workflows/android-build.yml` — 手動觸發建置 debug APK（android/ 平台目錄由 CI
  即時產生，不進版控；Node 22 為 Capacitor CLI 8 需求；background-runner 附帶的
  AAR 需補 flatDir 解析，workflow 內已處理）

## 啟用步驟

1. Settings → Pages → Source 選 `main` / `docs` 資料夾，存檔。
2. 接上台灣的 self-hosted runner 並設定 `TAIPOWER_RUNS_ON`（下一節）。沒接之前，Actions 手動跑
   `scrape-taipower-power` 會失敗，而且**不會** commit。
3. 開 `https://dofliu.github.io/taiwanPowerWatch/`。

## 台灣的 self-hosted runner

2026-11-26 15:43 UTC 最後一次成功之後，GitHub 代管的 runner 拿不到台電即時發電量。
`service.taipower.com.tw`（資料集 [8931](https://data.gov.tw/dataset/8931) 的下載網址）能完成 TLS，之後沒有資料回來；
`www.taipower.com.tw` 的 `genary.json` 在 GitHub runner 上是 403。拉長逾時、多試幾次、改標頭，都不會讓海外 runner 拿到檔案。
抓取程式因此：開放資料網址讀取最多 12 秒、試 3 次；`www.taipower.com.tw` 用瀏覽器標頭且只試一次；401/403/404 不重試；
先讀資料集 8931 的下載網址。資料時間比現在早超過 3 小時、比檔案裡已有的還舊、或認不出來，就失敗結束，**不改**
`docs/power_realtime.json`、`power_history.json`、`power_daily.json`、`grid_status.json`
（不會把舊快照的 `updated` 改成現在再 commit）。同一個資料時間也不重寫。

這個 workflow 只有台電步驟，沒有拆成另一個工作的非台電來源。本 repo 沒有 backfill；若以後加一個同樣打
`service.taipower.com.tw` 的回填 workflow，也要讀下面這個變數。`android-build` 是另一個手動 workflow，不讀台電。

**合併之後，台灣資料才會恢復。要做的是：**

1. 準備一台在台灣、一直開著的 Linux 機器（要能連外網的 HTTPS：GitHub、PyPI、台電、data.gov.tw）。
2. 到**這個 repo** 的 Settings → Actions → Runners → New self-hosted runner，照 GitHub 畫面上的 Linux 步驟安裝。
   標籤保留自動的 `self-hosted`，再加上 `linux` 與 `taipower`。裝成服務，登出後仍在跑。
3. **只註冊在 windfarmTaiwan 的 runner 不會接到這個 repo。** 個人帳號的 runner 是每個 repo 各一隻。
   同一台機器要再註冊一次給 `taiwanPowerWatch`（另一個 runner 目錄、同一組標籤）。
   兩個 repo 若放在同一個 GitHub organization，可以改註冊一隻 organization runner，讓兩個 repo 共用；
   個人帳號沒有「帳號層級、所有 repo 共用」的 runner。
4. runner 顯示 Idle 之後，Settings → Secrets and variables → Actions → Variables，新增 `TAIPOWER_RUNS_ON`，值一字不差：

   `["self-hosted","linux","taipower"]`

   與 windfarmTaiwan 用的是同一個值。沒設時仍用 `ubuntu-latest`（台電步驟失敗、整次執行是紅的，json 維持最後一次成功的內容）。
5. 到 Actions 對 `scrape-taipower-power` 按 **Run workflow**。`taipower` 工作要是綠的，而且 `docs/power_realtime.json` 的 `source_time` 要往前走。

不要在 runner 還沒接上、或已經關機時留著這個變數。排隊等 runner 的時間**不算**工作的 20 分鐘上限，整次執行會停在「執行中」。
`scrape-power` 這個 concurrency 會讓下一輪排程排在這次後面。runner 要關機時，先刪掉變數，就回到「海外 runner、很快失敗」的樣子。

這個 workflow 只有排程與手動觸發，沒有 `pull_request`。接上 self-hosted runner 之後不要加 `pull_request`：
別人的 PR 會在這台機器上跑。機器會拿到可以推上 `main` 的 `GITHUB_TOKEN`。這個工作沒有其他 Actions secret。

## 建置 Android App

**免本機環境（推薦先用）**：Actions 手動跑 `android-build`，完成後在 run 的 Artifacts 下載
`taiwanPowerWatch-debug-apk`，手機安裝（需允許未知來源）。

**本機開發**：`npm install && npx cap add android && npx cap sync android`，
再用 Android Studio 開 `android/`。上架 Google Play 需開發者帳號（一次性 US$25）與正式簽章。

## 資料來源與授權

- 政府資料開放平臺「台灣電力公司各機組發電量即時資訊」（[資料集 8931](https://data.gov.tw/dataset/8931)），每 10 分更新
- 台電電力供需資訊（備援：[資料集 19995](https://data.gov.tw/dataset/19995)）
- 政府資料開放授權條款－第 1 版
- 抽蓄/儲能之「負載」為負值照實呈現；分組對照表見 scraper 的 `GROUP_RULES`，
  未知類型歸入「其他」並於 log 揭露原始名稱，不寫入猜測值
