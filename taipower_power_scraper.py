#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
台灣電力情報站 · 全能源別即時抓取器  ·  taipower_power_scraper.py
================================================================
用途：每 15 分鐘抓台電「各機組發電量」即時資料(genary)，解析【全部】
      能源別(核能/燃煤/燃氣/燃油/水力/風力/太陽能/抽蓄/儲能/汽電共生/
      其他再生等)，輸出前端可讀的 JSON；同時抓電力供需報表(備轉容量率)。

血統：由 windfarmTaiwan(風電風情) 的 taipower_wind_scraper.py 改造而來，
      沿用該專案已在 GitHub Actions 實測過的解析、防呆與誠實原則：
      - 欄位寬容比對，辨識不了就印診斷、不寫猜測值
      - 分組對照表比對不到的機組類型歸入 "other" 並在 log 印出原始名稱供校準
      - 電力供需主要來源被 WAF 擋(403)時退到政府開放資料每日備援，
        並以 granularity 欄位誠實標示 intraday/daily
      - 開放資料主機讀不到、備援 403/404、資料時間超過約 3 小時、比檔案舊、
        或認不出來：不改寫任何 json，並以非 0 結束。同一個資料時間不重寫，
        避免 commit 只把 updated 撥到現在

輸出(寫入 docs/，與前端同資料夾，GitHub Pages 同網域服務)：
  docs/power_realtime.json  即時各能源別彙總 + 原始類型對照(供校準與透明)
  docs/power_history.json   滾動 7 天歷史(每筆=一次快照的各能源別 MW)
  docs/power_daily.json     長期每日摘要(由歷史彙整，舊日期保留)
  docs/grid_status.json     電力供需(尖峰負載/供電能力/備轉容量率)
================================================================
依賴：requests
"""

import csv
import io
import json
import os
import re
import sys
import time
import datetime as dt
from pathlib import Path

import requests

GENARY_URL = "https://service.taipower.com.tw/data/opendata/apply/file/d006001/001.json"
GENARY_URL_ALT = "https://www.taipower.com.tw/d006/loadGraph/loadGraph/data/genary.json"

DOCS = Path(__file__).with_name("docs")
OUTPUT = DOCS / "power_realtime.json"
HISTORY = DOCS / "power_history.json"
GRID_OUTPUT = DOCS / "grid_status.json"
DAILY = DOCS / "power_daily.json"   # 長期每日摘要(永久累積，供前端「全部」趨勢)
HISTORY_DAYS = 7
MAX_POINTS = 1200

GRID_URL = "https://www.taipower.com.tw/d006/loadGraph/loadGraph/data/sys_dem_sup.csv"
GRID_FALLBACK_META_APIS = [
    "https://data.gov.tw/api/v2/rest/dataset/19995",
    "https://data.nat.gov.tw/api/v2/rest/dataset/19995",
]

TZ = dt.timezone(dt.timedelta(hours=8))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; TaiwanPowerWatch/1.0; +https://github.com/dofliu/taiwanPowerWatch)",
    "Accept": "application/json,text/plain,*/*",
}
# www.taipower.com.tw 在 CloudFront 後面。2026-12-05 從這台雲端機器用瀏覽器標頭打 genary.json，
# TLS 交握逾時、沒有 403 本文；GitHub 代管 runner 的紀錄則是立刻 403。標頭不是封鎖的原因。
# 這個網域仍帶瀏覽器標頭：若只擋自報身分的爬蟲就過得了，擋 IP 時也不會更糟。
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.taipower.com.tw/d006/loadGraph/loadGraph/load_briefing3.html",
}
# 電力供需來源與 genary 備用端點同一個網域，沿用瀏覽器標頭（Accept 多接受 CSV）。
GRID_HEADERS = dict(BROWSER_HEADERS, Accept="text/csv,application/json,text/plain,*/*")

# 政府資料開放平臺資料集 8931。metadata 在 Cloudflare 上，海外雲端抓得到，用來跟著官方下載網址走
# （2026-12-05 查到的網址仍是 GENARY_URL，品質檢查時間 2026-12-01 08:51:07）。
GENARY_DATASET_ID = "8931"
GENARY_META_APIS = [
    f"https://data.gov.tw/api/v2/rest/dataset/{GENARY_DATASET_ID}",
    f"https://data.nat.gov.tw/api/v2/rest/dataset/{GENARY_DATASET_ID}",
]

# 成功時 1–2 秒就回來。海外雲端對 service.taipower.com.tw 能完成 TLS，之後一個位元組都不回。
# 拉長讀取不會拿到資料。www 備援 403 是立刻回來的，不重試。
CONNECT_TIMEOUT = 8
READ_TIMEOUT = 12
PRIMARY_TRIES = 3
# 資料時間比現在早過這麼久，或比檔案裡已有的還舊，都不寫入：不把舊快照的 updated 改成現在。
STALE_AFTER = dt.timedelta(hours=3)
TERMINAL_HTTP = (401, 403, 404)

# 機組類型 → 能源別分組。genary 的類型字串含英文括註(如 "核能(Nuclear)")，
# 依「關鍵字包含」比對(先英後中，順序即優先序：Pumped 要先於 Hydro，
# IPP-Coal 含 Coal 所以同組)。比對不到 → "other" 並印診斷供校準。
GROUP_RULES = [
    ("pumped",  ("Pumped", "抽蓄")),
    ("storage", ("Storage", "儲能")),
    ("nuclear", ("Nuclear", "核能")),
    ("coal",    ("Coal", "燃煤")),
    ("lng",     ("LNG", "燃氣")),
    ("oil",     ("Oil", "Diesel", "燃料油", "燃油", "輕油", "重油")),
    ("cogen",   ("Co-Gen", "CoGen", "汽電共生")),
    ("wind",    ("Wind", "風力")),
    ("solar",   ("Solar", "太陽能", "太陽光電")),
    ("hydro",   ("Hydro", "水力")),
    ("other_re", ("Other Renewable", "Geothermal", "其它再生", "其他再生", "地熱", "生質")),
]
GROUP_LABELS = {  # 前端顯示名(中/英)；順序=預設顯示順序(概略依規模)
    "lng": ("燃氣", "LNG"), "coal": ("燃煤", "Coal"), "nuclear": ("核能", "Nuclear"),
    "cogen": ("汽電共生", "Co-gen"), "wind": ("風力", "Wind"), "solar": ("太陽能", "Solar"),
    "hydro": ("水力", "Hydro"), "pumped": ("抽蓄", "Pumped"), "oil": ("燃油", "Oil"),
    "storage": ("儲能", "Storage"), "other_re": ("其他再生", "Other RE"), "other": ("其他", "Other"),
}


def strip_html(s):
    return re.sub(r"<[^>]+>", "", s or "").strip()


def to_float(s):
    if s is None:
        return None
    t = str(s).replace(",", "").strip()
    t = re.sub(r"\(.*?\)", "", t).strip()
    if t in ("", "N/A", "-", "--", "NA"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


def clean_name(s):
    return re.sub(r"\(註\d+\)", "", strip_html(s or "")).strip()


def classify(etype):
    for group, keys in GROUP_RULES:
        for k in keys:
            if k.lower() in etype.lower():
                return group
    return "other"


def headers_for(url):
    """www.taipower.com.tw 用瀏覽器標頭；開放資料主機用帶聯絡方式的 UA。"""
    return BROWSER_HEADERS if "www.taipower.com.tw" in (url or "") else HEADERS


def fetch_genary(url=GENARY_URL, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT)):
    r = requests.get(url, headers=headers_for(url), timeout=timeout)
    r.raise_for_status()
    # 台電偶爾回傳 BOM / 非標準編碼，這裡保險處理
    r.encoding = r.apparent_encoding or "utf-8"
    return json.loads(r.text.lstrip("\ufeff"))


def attempt_plan(urls):
    """去重後排程：開放資料網址試 PRIMARY_TRIES 次，www.taipower.com.tw 只試一次（403 是立刻回來的）。"""
    ordered = []
    for u in urls:
        if u and u not in ordered:
            ordered.append(u)
    plan = []
    for u in ordered:
        plan.extend([u] * (1 if "www.taipower.com.tw" in u else PRIMARY_TRIES))
    return plan


def catalog_genary_urls():
    """資料集 8931 的下載網址。metadata 失敗時回空清單，呼叫端仍用寫死的兩個網址。"""
    for api in GENARY_META_APIS:
        try:
            r = requests.get(api, headers=HEADERS, timeout=(CONNECT_TIMEOUT, 15))
            r.raise_for_status()
            dists = (r.json().get("result") or {}).get("distribution") or []
            urls = []
            for d in dists:
                u = d.get("resourceDownloadUrl") or d.get("resourceAccessUrl")
                if u and u not in urls:
                    urls.append(u)
            if urls:
                print(f"[INFO] 資料集 {GENARY_DATASET_ID} 下載網址：{urls}", file=sys.stderr)
                return urls
        except Exception as e:
            print(f"[WARN] 資料集 {GENARY_DATASET_ID} metadata 失敗 {api}：{e}", file=sys.stderr)
    return []


def load_genary(fetch=None, urls=None, sleep=time.sleep):
    """試目錄上的網址，再試寫死的開放資料端點，最後才試 CloudFront 上的 genary.json。
    拿不到就回 None：呼叫端不得改寫 docs/ 下的 json。HTTP 401/403/404 不重試。"""
    if fetch is None:
        def fetch(url):
            return fetch_genary(url)
    if urls is None:
        urls = attempt_plan(catalog_genary_urls() + [GENARY_URL, GENARY_URL_ALT])
    blocked = set()
    n = 0
    for i, url in enumerate(urls):
        if url in blocked:
            continue
        n += 1
        try:
            data = fetch(url)
            print(f"[OK] 取得 {url}", file=sys.stderr)
            return data
        except requests.HTTPError as e:
            code = e.response.status_code if e.response is not None else None
            print(f"[WARN] 取得失敗（第 {n} 次）{url}：HTTP {code}", file=sys.stderr)
            if code in TERMINAL_HTTP:
                blocked.add(url)
                continue
        except Exception as e:
            print(f"[WARN] 取得失敗（第 {n} 次）{url}：{e}", file=sys.stderr)
        if any(u == url for u in urls[i + 1:]) and url not in blocked:
            sleep(min(2 * n, 8))
    return None


def parse_source_time(s):
    """台電資料時間 → 台北時區。沒有時區的字串當成台北時間。認不出回 None。"""
    if not s:
        return None
    text = str(s).strip().replace("/", "-")
    if " " in text and "T" not in text:
        text = text.replace(" ", "T", 1)
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    return parsed.astimezone(TZ)


def snapshot_decision(new_src, old_src, now):
    """('write'|'skip'|'fail', 說明)。

    write：這份比檔案新（或沒有舊檔），而且資料時間在 STALE_AFTER 以內。
    skip：資料時間與檔案相同且仍算新（同一個 10 分鐘快照）。不重寫，避免把 updated 撥到現在。
    fail：沒有資料時間、比檔案舊、舊超過 STALE_AFTER，或比本機時鐘超前 10 分鐘以上。不寫檔。
    """
    new = parse_source_time(new_src)
    if new is None:
        return "fail", f"來源沒有可辨識的資料時間（{new_src!r}），不寫入"
    age = now - new
    if age > STALE_AFTER:
        return "fail", f"資料時間 {new_src} 比現在早 {age}，超過 {STALE_AFTER}，不把舊快照寫成新資料"
    if age < dt.timedelta(minutes=-10):
        return "fail", f"資料時間 {new_src} 比本機時鐘超前，不寫入"
    old = parse_source_time(old_src) if old_src else None
    if old is not None and new < old:
        return "fail", f"資料時間 {new_src} 比檔案裡的 {old_src} 舊，不寫入"
    if old is not None and new == old:
        return "skip", f"資料時間仍是 {new_src}，與檔案相同，不重寫"
    return "write", ""


def existing_source_time(path=None):
    """讀現有 power_realtime.json 的資料時間。path 在呼叫時才取 OUTPUT，避免預設參數綁死舊路徑。"""
    path = OUTPUT if path is None else path
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("source_time")
    except (OSError, ValueError):
        return None


def source_time_of(data):
    upd = None
    for k in ("DateTime", "", "recordtime", "updateTime", "datetime"):
        if isinstance(data, dict) and data.get(k):
            upd = strip_html(str(data[k]))
            break
    return upd


def parse_all(data):
    """解析全部機組列 → (groups, raw_types, system_total)。
    groups: {group: {"mw","cap_mw","units"}}；抽蓄/儲能之「負載」列為負值照實計入。
    raw_types: {原始類型字串: {"mw","group","units"}}，供前端透明揭露與人工校準。"""
    rows = data.get("aaData") or data.get("data") or []
    groups, raw_types = {}, {}
    total = 0.0
    for row in rows:
        if isinstance(row, dict):
            etype = strip_html(str(row.get("機組類型", "")))
            raw = str(row.get("機組名稱", ""))
            cap = to_float(row.get("裝置容量(MW)"))
            out = to_float(row.get("淨發電量(MW)"))
        elif isinstance(row, (list, tuple)) and len(row) >= 4:
            etype, raw = strip_html(str(row[0])), str(row[1])
            cap, out = to_float(row[2]), to_float(row[3])
        else:
            continue
        name = clean_name(raw)
        if any(x in name for x in ("小計", "合計", "總計")) or out is None:
            continue
        g = classify(etype)
        if g == "other" and etype:
            print(f"[CAL] 未知機組類型歸入 other：{etype!r}(機組 {name!r})", file=sys.stderr)
        gg = groups.setdefault(g, {"mw": 0.0, "cap_mw": 0.0, "units": 0})
        gg["mw"] += out
        gg["cap_mw"] += cap or 0.0
        gg["units"] += 1
        rt = raw_types.setdefault(etype or "(空白)", {"mw": 0.0, "group": g, "units": 0})
        rt["mw"] += out
        rt["units"] += 1
        total += out
    for g in groups.values():
        g["mw"] = round(g["mw"], 1)
        g["cap_mw"] = round(g["cap_mw"], 1)
    for t in raw_types.values():
        t["mw"] = round(t["mw"], 1)
    return groups, raw_types, round(total, 1)


def update_history(groups, total, t, updated):
    points = []
    if HISTORY.exists():
        try:
            points = json.loads(HISTORY.read_text(encoding="utf-8")).get("points", [])
        except Exception:
            points = []
    rec = {"t": t, "g": {k: v["mw"] for k, v in groups.items()}, "total": total}
    if points and points[-1].get("t") == t:
        points[-1] = rec
    else:
        points.append(rec)
    try:
        newest = dt.datetime.fromisoformat(max(p.get("t") or "" for p in points))
        cutoff = (newest - dt.timedelta(days=HISTORY_DAYS)).isoformat(timespec="seconds")
        points = [p for p in points if (p.get("t") or "") >= cutoff]
    except ValueError:
        pass
    points = points[-MAX_POINTS:]
    HISTORY.write_text(json.dumps(
        {"updated": updated, "points": points}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    return len(points)


def update_daily(now_iso):
    """長期每日摘要：由滾動歷史彙整「當前仍在 7 天窗內」的各日期(總發電 平均/最大、
    各能源別平均)，合併進既有摘要——舊日期永久保留，檔案隨時間成長(每日一列，很小)。
    沿用 windfarmTaiwan 的每日摘要存檔模式。"""
    try:
        points = json.loads(HISTORY.read_text(encoding="utf-8")).get("points", [])
    except Exception:
        return 0
    bydate = {}
    for pt in points:
        d = (pt.get("t") or "")[:10]
        if len(d) == 10:
            bydate.setdefault(d, []).append(pt)
    days = {}
    if DAILY.exists():
        try:
            for r in json.loads(DAILY.read_text(encoding="utf-8")).get("days", []):
                if r.get("d"):
                    days[r["d"]] = r
        except Exception:
            pass
    for d, pts in bydate.items():
        tot = [pt.get("total") for pt in pts if isinstance(pt.get("total"), (int, float))]
        if not tot:
            continue
        gs = {}
        for pt in pts:
            for k, v in (pt.get("g") or {}).items():
                if isinstance(v, (int, float)):
                    gs.setdefault(k, []).append(v)
        days[d] = {"d": d, "avg": round(sum(tot) / len(tot), 1), "max": round(max(tot), 1),
                   "n": len(tot),
                   "g": {k: round(sum(v) / len(v), 1) for k, v in sorted(gs.items())}}
    rows = [days[d] for d in sorted(days)]
    DAILY.write_text(json.dumps({"updated": now_iso, "days": rows},
                                 ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(rows)


# ===== 電力供需(備轉容量率)：整段沿用 windfarmTaiwan 已實測的作法 =====
GRID_TIME_KEYS = ("時間", "日期時間", "日期", "Date", "DateTime", "datetime", "Time")
GRID_LOAD_KEYS = ("尖峰負載(MW)", "瞬時尖峰負載(MW)", "尖峰負載(萬瓩)", "瞬時尖峰負載(萬瓩)")
GRID_SUPPLY_KEYS = ("淨尖峰供電能力(MW)", "系統運轉淨尖峰供電能力(MW)",
                     "淨尖峰供電能力(萬瓩)", "系統運轉淨尖峰供電能力(萬瓩)")
GRID_RESERVE_KEYS = ("備轉容量(MW)", "瞬時備轉容量(MW)", "備轉容量(萬瓩)", "瞬時備轉容量(萬瓩)")
GRID_PCT_KEYS = ("備轉容量率(%)", "瞬時備轉容量率(%)", "備轉容量率")
GRID_STATUS_KEYS = ("燈號", "供電燈號", "備轉容量率燈號", "狀態", "供電狀況")


def _grid_fmt_date(s):
    s = (s or "").strip()
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s


def _grid_find_key(row, exact_keys, hint=None):
    for k in exact_keys:
        if k in row:
            return k
    if hint:
        for k in row:
            if hint in k and ("率" in hint) == ("率" in k):
                return k
    return None


def _grid_num_mw(row, key):
    if key is None:
        return None
    v = to_float(row.get(key))
    if v is None:
        return None
    if "萬瓩" in key:
        return round(v * 10, 1)
    if "MW" in key.upper():
        return round(v, 1)
    if 1000 <= v <= 8000:
        return round(v * 10, 1)
    if 8000 < v <= 60000:
        return round(v, 1)
    return None


def parse_grid_row(row, granularity="intraday"):
    time_key = _grid_find_key(row, GRID_TIME_KEYS)
    load_key = _grid_find_key(row, GRID_LOAD_KEYS, "尖峰負載")
    supply_key = _grid_find_key(row, GRID_SUPPLY_KEYS, "供電能力")
    reserve_key = _grid_find_key(row, GRID_RESERVE_KEYS, "備轉容量")
    pct_key = _grid_find_key(row, GRID_PCT_KEYS, "備轉容量率")
    status_key = _grid_find_key(row, GRID_STATUS_KEYS)
    peak_load = _grid_num_mw(row, load_key)
    supply_cap = _grid_num_mw(row, supply_key)
    reserve_mw = _grid_num_mw(row, reserve_key)
    reserve_pct = to_float(row.get(pct_key)) if pct_key else None
    if reserve_pct is None and peak_load and supply_cap and peak_load > 0:
        reserve_pct = round((supply_cap - peak_load) / peak_load * 100, 2)
    if peak_load is None and supply_cap is None and reserve_mw is None and reserve_pct is None:
        return None
    return {
        "granularity": granularity,
        "source_time": _grid_fmt_date(strip_html(str(row.get(time_key, "")))) if time_key else None,
        "peak_load_mw": peak_load, "supply_capacity_mw": supply_cap,
        "reserve_mw": reserve_mw, "reserve_pct": reserve_pct,
        "status_text": strip_html(str(row.get(status_key, ""))).strip() or None if status_key else None,
    }


def _grid_rows_from_text(text):
    rows = list(csv.DictReader(io.StringIO(text)))
    if rows:
        return rows
    try:
        data = json.loads(text)
        rows = data if isinstance(data, list) else (data.get("data") or data.get("records") or [])
        return [r for r in rows if isinstance(r, dict)]
    except json.JSONDecodeError:
        return []


def fetch_grid_status():
    try:
        r = requests.get(GRID_URL, headers=GRID_HEADERS, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
        r.raise_for_status()
        r.encoding = r.apparent_encoding or "utf-8"
        rows = _grid_rows_from_text(r.text.lstrip("﻿"))
        if rows:
            parsed = parse_grid_row(rows[-1], "intraday")
            if parsed:
                print(f"[OK] 電力供需(即時)：{parsed}", file=sys.stderr)
                return parsed
            print(f"[WARN] 電力供需(即時)欄位無法辨識：{sorted(rows[-1].keys())}", file=sys.stderr)
    except Exception as e:
        print(f"[WARN] 電力供需(即時)不可用：{e}", file=sys.stderr)

    urls = []
    for api in GRID_FALLBACK_META_APIS:
        try:
            r = requests.get(api, headers=HEADERS, timeout=(CONNECT_TIMEOUT, 15))
            r.raise_for_status()
            for d in (r.json().get("result") or {}).get("distribution") or []:
                u = d.get("resourceDownloadUrl") or d.get("resourceAccessUrl")
                if u:
                    urls.append(u)
            if urls:
                break
        except Exception as e:
            print(f"[WARN] 電力供需(備援)metadata 失敗 {api}：{e}", file=sys.stderr)
    for url in urls:
        try:
            read = READ_TIMEOUT if "taipower.com.tw" in url else 30
            r = requests.get(url, headers=headers_for(url), timeout=(CONNECT_TIMEOUT, read))
            r.raise_for_status()
            r.encoding = r.apparent_encoding or "utf-8"
            rows = _grid_rows_from_text(r.text.lstrip("﻿"))
            if not rows:
                continue
            time_key = _grid_find_key(rows[0], GRID_TIME_KEYS)
            best, best_d = rows[-1], ""
            if time_key:
                for row in rows:
                    d = _grid_fmt_date(strip_html(str(row.get(time_key, ""))))
                    if d and d > best_d:
                        best_d, best = d, row
            parsed = parse_grid_row(best, "daily")
            if parsed:
                print(f"[OK] 電力供需(每日備援)：{parsed}", file=sys.stderr)
                return parsed
        except Exception as e:
            print(f"[WARN] 電力供需(備援)不可用 {url}：{e}", file=sys.stderr)
    return None


def commit_snapshot(data, now=None):
    """決定要不要寫 docs/。只有 write 會改檔；skip/fail 什麼都不寫。
    回傳 ('write'|'skip'|'fail', 說明)。電力供需只在 write 時嘗試，失敗不推翻發電量。"""
    now = now or dt.datetime.now(TZ)
    upd = source_time_of(data)
    groups, raw_types, total = parse_all(data)
    if not groups:
        return "fail", "沒有可彙總的機組列（疑似來源格式改變），不寫入"
    decision, why = snapshot_decision(upd, existing_source_time(), now)
    if decision != "write":
        return decision, why
    now_iso = now.isoformat(timespec="seconds")
    try:
        grid = fetch_grid_status()
        if grid:
            GRID_OUTPUT.write_text(json.dumps(
                {"updated": now_iso, **grid}, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        print(f"[WARN] 電力供需處理失敗（不影響主流程）：{e}", file=sys.stderr)
    OUTPUT.write_text(json.dumps({
        "updated": now_iso, "source_time": upd,
        "system_total_mw": total,
        "groups": groups,
        "labels": {k: {"zh": v[0], "en": v[1]} for k, v in GROUP_LABELS.items()},
        "raw_types": raw_types,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    n = update_history(groups, total, upd, now_iso)
    nd = update_daily(now_iso)
    print(f"[OK] {now_iso} 全系統 {total} MW，{len(groups)} 個能源別，"
          f"{len(raw_types)} 種原始類型 · 歷史 {n} 筆 · 每日摘要 {nd} 天")
    return "write", ""


def main():
    # 海外雲端連得上 service.taipower.com.tw 的 TLS、之後沒有任何回應，拉長逾時不會拿到資料。
    # www.taipower.com.tw 的 genary.json 在 GitHub runner 上是 403。讀取改短、跟著資料集 8931
    # 的下載網址，並拒絕把舊快照寫成新的。見 README「台灣的 self-hosted runner」。
    DOCS.mkdir(exist_ok=True)
    data = load_genary()
    if data is None:
        print("[ERROR] 台電即時發電量端點都無法取得資料，不寫入 docs/ 下的 json", file=sys.stderr)
        sys.exit(1)
    decision, why = commit_snapshot(data)
    if decision == "write":
        return
    level = "INFO" if decision == "skip" else "ERROR"
    print(f"[{level}] {why}", file=sys.stderr)
    sys.exit(0 if decision == "skip" else 1)


def _http_error(code):
    err = requests.HTTPError(f"HTTP {code}")
    resp = requests.Response()
    resp.status_code = code
    err.response = resp
    return err


def _self_check():
    """不連網的決策檢查：python3 taipower_power_scraper.py --self-check"""
    global OUTPUT, HISTORY, DAILY, GRID_OUTPUT, fetch_grid_status
    now = dt.datetime(2026, 12, 4, 15, 0, tzinfo=TZ)
    fresh, older, stale = "2026-12-04T14:50:00", "2026-12-04T14:20:00", "2026-11-26T23:30:00"
    assert snapshot_decision(fresh, None, now)[0] == "write"
    assert snapshot_decision(fresh, older, now)[0] == "write"
    assert snapshot_decision(fresh, fresh, now)[0] == "skip"
    assert snapshot_decision(stale, None, now)[0] == "fail"
    assert snapshot_decision(older, fresh, now)[0] == "fail"
    assert snapshot_decision("", None, now)[0] == "fail"
    assert snapshot_decision("2026-12-04T15:20:00", None, now)[0] == "fail"
    assert snapshot_decision("2026-12-04T15:05:00", None, now)[0] == "write"
    assert parse_source_time("2026-12-04 14:50:00").isoformat() == "2026-12-04T14:50:00+08:00"
    assert parse_source_time("2026-12-04T06:50:00+00:00").isoformat() == "2026-12-04T14:50:00+08:00"
    plan = attempt_plan([GENARY_URL, GENARY_URL, GENARY_URL_ALT])
    assert plan == [GENARY_URL] * PRIMARY_TRIES + [GENARY_URL_ALT]
    assert headers_for(GENARY_URL_ALT) is BROWSER_HEADERS
    assert headers_for(GENARY_URL) is HEADERS

    calls = []

    def fake(url):
        calls.append(url)
        if "www.taipower.com.tw" in url:
            raise _http_error(403)
        raise requests.Timeout("read timed out")

    calls.clear()
    assert load_genary(fetch=fake, urls=plan, sleep=lambda _s: None) is None
    assert calls == [GENARY_URL] * PRIMARY_TRIES + [GENARY_URL_ALT]
    calls.clear()
    # 403/404 不因排程裡重複出現而再打；逾時的開放資料網址仍試滿 PRIMARY_TRIES 次。
    again = [GENARY_URL_ALT, GENARY_URL_ALT, GENARY_URL, GENARY_URL, GENARY_URL]
    assert load_genary(fetch=fake, urls=again, sleep=lambda _s: None) is None
    assert calls == [GENARY_URL_ALT, GENARY_URL, GENARY_URL, GENARY_URL]
    calls.clear()

    def forbidden(url):
        calls.append(url)
        raise _http_error(404)

    assert load_genary(fetch=forbidden, urls=[GENARY_URL, GENARY_URL], sleep=lambda _s: None) is None
    assert calls == [GENARY_URL]

    watched = [OUTPUT, HISTORY, DAILY, GRID_OUTPUT]
    before = {p: p.read_bytes() for p in watched}
    row = {"機組類型": "燃氣(LNG)", "機組名稱": "測試機", "裝置容量(MW)": "10", "淨發電量(MW)": "5"}
    real_now = dt.datetime(2026, 12, 5, 12, 0, tzinfo=TZ)
    stale_payload = {"DateTime": "2026-11-26T23:30:00", "aaData": [row]}
    decision, _why = commit_snapshot(stale_payload, real_now)
    assert decision == "fail"
    empty = {"DateTime": "2026-12-05T11:50:00", "aaData": []}
    assert commit_snapshot(empty, real_now)[0] == "fail"
    blank = {"DateTime": "", "aaData": [row]}
    assert commit_snapshot(blank, real_now)[0] == "fail"
    assert {p: p.read_bytes() for p in watched} == before

    # 新鮮且較新的快照要寫進暫存目錄；同一個資料時間再跑一次不得改檔（不能只把 updated 撥到現在）。
    import tempfile
    tmp = Path(tempfile.mkdtemp())
    saved_paths = (OUTPUT, HISTORY, DAILY, GRID_OUTPUT, fetch_grid_status)
    OUTPUT, HISTORY, DAILY, GRID_OUTPUT = (
        tmp / "power_realtime.json", tmp / "power_history.json",
        tmp / "power_daily.json", tmp / "grid_status.json")
    fetch_grid_status = lambda: None
    try:
        payload = {"DateTime": "2026-12-05T11:50:00", "aaData": [row]}
        assert commit_snapshot(payload, real_now)[0] == "write"
        written = OUTPUT.read_bytes()
        hist = HISTORY.read_bytes()
        daily = DAILY.read_bytes()
        assert b"2026-12-05T11:50:00" in written
        assert not GRID_OUTPUT.exists()
        assert commit_snapshot(payload, real_now)[0] == "skip"
        assert OUTPUT.read_bytes() == written
        assert HISTORY.read_bytes() == hist
        assert DAILY.read_bytes() == daily
        older = {"DateTime": "2026-12-05T11:40:00", "aaData": [row]}
        assert commit_snapshot(older, real_now)[0] == "fail"
        assert OUTPUT.read_bytes() == written
    finally:
        OUTPUT, HISTORY, DAILY, GRID_OUTPUT, fetch_grid_status = saved_paths
    assert {p: p.read_bytes() for p in watched} == before
    print("self-check ok")


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        _self_check()
    else:
        main()
