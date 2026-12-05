# 待辦 · TODO

## 已知限制（資料要恢復仍要換執行環境；程式已改成失敗就不改檔）

- [ ] 即時發電量（資料集 8931，`service.taipower.com.tw`）從 2026-11-26 15:43 UTC 最後一次成功之後，
      GitHub 代管 runner 拿不到：讀取逾時，備援 `www.taipower.com.tw` 的 genary.json 回 403。
      拉長逾時沒用。抓取程式已改成拿不到 3 小時內、且比檔案新的資料時間就不改 `docs/*.json`，
      工作仍會失敗（紅的）。要恢復：台灣的 self-hosted runner 加上 repository variable
      `TAIPOWER_RUNS_ON` = `["self-hosted","linux","taipower"]`。步驟見 README
      「台灣的 self-hosted runner」。只註冊在 windfarmTaiwan 的那一隻不會接到這個 repo。
      本 repo 沒有 backfill，中間缺的天數不會自動補上；7 天歷史從下一筆新鮮快照重新累積。
- [ ] 備轉容量率即時來源（`sys_dem_sup.csv`）在 GitHub Actions 雲端 CI 的 IP 上會被台電 WAF
      擋掉（403），瀏覽器 header 也繞不過去，因此目前 `docs/grid_status.json` 幾乎都是退到
      每日備援（資料集 19995），觀察落後可達 1～2 個月。前端／App 通知已誠實標示
      `granularity:"daily"` 與「非即時，截至 YYYY-MM-DD」，不會冒充即時值。
      上一項的台灣 runner 是否讓這份即時報表通過，這次沒有從台灣重測；在那之前每日備援仍是退路。
      與風電風情（windfarmTaiwan）共用同一段邏輯與同一限制。
      因應此限制，前端已加「本站估算可調度餘裕」（僅計燃氣/燃煤/核能/汽電共生/燃油/水力/
      抽蓄/儲能，排除看天吃飯的太陽能與風力，避免嚴重高估），但只做顯示，**不接入**供電警戒
      推播（`runners/alert.js` 仍只採信官方 `grid_status.json`）——已驗證純用總裝置容量減目前
      發電量會嚴重高估（曾算出 50%+ 這種不合理數字），此估算仍未計歲修/故障機組容量、也非
      官方「尖峰負載」定義，僅供參考。

## 待評估／待使用者決定方向（不要自作主張動工）

- [ ] 若上述 WAF 問題有解，備轉容量率的長期趨勢／每日摘要可比照發電趨勢圖一併呈現
- [ ] 是否需要上架 Google Play（需開發者帳號＋正式簽章，目前僅 CI 建置 debug APK）
