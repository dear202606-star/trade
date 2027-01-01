# -*- coding: utf-8 -*-
"""monthly_pick.py — 月度信号（GitHub Actions 专用，无需本地缓存）

严格对齐策略口径（output/排名策略对比.html）：
  1. 股票池：当前标普500 成分股
  2. 过滤：股价 >= 5 美元；过去 12 个月日均成交额 >= 2000 万美元
  3. 排序：过去 12 个自然月涨幅（adj）
  4. 持仓：前 3 名；同一 GICS 行业最多 2 只，出现 2 只时该行业权重上限 60%
  5. 换仓：**每年 12 月末锁定**，次年全年不变；其余月份只监控开关
  6. 开关：标普500 上月收盘 < 10 月均线 -> 整体仓位减半
"""
import os, sys, json, re, time, argparse, datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests
import pandas as pd

import market_data

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/128.0"
PAT = re.compile(r"\(\s*(\[.*\])\s*\)", re.S)
NICE = [1.5, 2, 2.5, 3, 4, 5, 6, 7, 8, 10, 12, 15, 20, 25, 30, 40, 50, 100]
PIPELINE_VERSION = "2.1"   # 数据同源(新浪)+年度锁定+实盘跟踪
MIN_PRICE = 5.0
MIN_DV = 20e6
TOPN_LIST = 10
FINAL_N = 3
SECTOR_WEIGHT_CAP = 0.60


_MEMBERS = None


def official_month_for(latest):
    """年度持仓的排名基准月：latest 是 12 月则用它（次年持有），否则用上一年 12 月。"""
    if latest.endswith("-12"):
        return latest
    return "%d-12" % (int(latest[:4]) - 1)


def members_at(ym):
    """返回 yyyy-mm 月末属于标普 500 的股票集合（时点成分，防未来函数）"""
    global _MEMBERS
    if _MEMBERS is None:
        import datafeed
        m = datafeed.load_members()
        m["start_date"] = m["start_date"].astype(str)
        m["end_date"] = m["end_date"].fillna("2099-12-31").astype(str)
        _MEMBERS = m
    import calendar
    y, mm = int(ym[:4]), int(ym[5:7])
    day = "%04d-%02d-%02d" % (y, mm, calendar.monthrange(y, mm)[1])
    m = _MEMBERS
    return set(m[(m["start_date"] <= day) & (m["end_date"] >= day)]["ticker"].unique().tolist())


def nice_ratio(k, tol=0.04):
    best = min(NICE, key=lambda z: abs(z - k))
    return best if abs(best - k) / k <= tol else None


def get(url, tries=4, timeout=30):
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
            if r.status_code == 200:
                return r
        except Exception as e:
            last = e
        time.sleep(1.2 + i)
    raise RuntimeError(f"GET failed {url}: {last}")


# 标普500成分股数据源（按优先级容灾）。
# 2027-01-01 修复：原 fja05680/sp500 已 404 失效，改用 datasets/s-and-p-500-companies
# （每周自动更新，字段 Symbol/Security/GICS Sector 与原代码兼容），并保留两个备用源。
SP500_SOURCES = [
    "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv",
    "https://raw.githubusercontent.com/Ezra-Zhao/sp500-constituents-dataset/main/data/sp500.csv",
    "https://raw.githubusercontent.com/louissll/sp500-historical-constituents/main/sp500_current.csv",
]


def fetch_sp500():
    from io import StringIO
    last_err = None
    for url in SP500_SOURCES:
        try:
            r = get(url)
            df = pd.read_csv(StringIO(r.text))
            # 兼容不同源的列名：统一映射到 Symbol/Security/GICS Sector
            colmap = {}
            for c in df.columns:
                cl = c.strip().lower()
                if cl in ("symbol", "ticker"):
                    colmap[c] = "Symbol"
                elif cl in ("security", "company", "name"):
                    colmap[c] = "Security"
                elif cl in ("gics sector", "sector", "gics_sector"):
                    colmap[c] = "GICS Sector"
            df = df.rename(columns=colmap)
            if "Symbol" not in df.columns:
                raise RuntimeError(f"missing Symbol column in {url}")
            df["Symbol"] = df["Symbol"].astype(str).str.strip()
            # sector 列在部分源可能缺失，补空列保证下游不崩
            if "GICS Sector" not in df.columns:
                df["GICS Sector"] = ""
            return df[["Symbol", "Security", "GICS Sector"]].rename(
                columns={"Symbol": "ticker", "Security": "name", "GICS Sector": "sector"})
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"all SP500 sources failed: {last_err}")


def fetch_history(tk):
    """返回 [[ym, adj_close, raw_close, month_volume], ...]，自建拆股复权"""
    url = ("https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/x/"
           f"US_MinKService.getDailyK?symbol={tk}")
    for _ in range(3):
        try:
            r = requests.get(url, headers={"User-Agent": UA,
                                           "Referer": "https://finance.sina.com.cn"},
                             timeout=30)
            m = PAT.search(r.text)
            if not m:
                return None
            arr = json.loads(m.group(1))
            if not arr:
                return None
            out, factor = [], 1.0
            prev_c = prev_v = None
            cur_ym = cur_adj = cur_raw = None
            cur_v = 0.0
            for x in arr:
                try:
                    d, c = x["d"], float(x["c"])
                    v = float(x.get("v") or 0)
                    o = float(x.get("o") or 0)
                except Exception:
                    continue
                if c <= 0 or not d[:4].isdigit():
                    continue
                if prev_c and prev_c > 0:
                    K = None
                    if o > 0:
                        k1 = prev_c / o
                        if k1 >= 1.45 or k1 <= 0.69:
                            nk = nice_ratio(k1 if k1 >= 1 else 1 / k1)
                            if nk:
                                K = nk if k1 >= 1 else 1.0 / nk
                    if K is None:
                        k2 = prev_c / c
                        if k2 >= 1.45 or k2 <= 0.69:
                            nk = nice_ratio(k2 if k2 >= 1 else 1 / k2, tol=0.025)
                            if nk:
                                K = nk if k2 >= 1 else 1.0 / nk
                    if K is not None and prev_v and prev_v > 0:
                        if 0.25 <= (v / prev_v) / K <= 4.0:
                            factor *= K
                ym = d[:7]
                if ym != cur_ym:
                    if cur_ym:
                        out.append([cur_ym, cur_adj, cur_raw, cur_v])
                    cur_ym, cur_v = ym, 0.0
                cur_adj, cur_raw = c * factor, c
                cur_v += v
                prev_c, prev_v = c, v
            if cur_ym:
                out.append([cur_ym, cur_adj, cur_raw, cur_v])
            return out
        except Exception:
            time.sleep(0.8)
    return None


def month_end_series(rows):
    df = pd.DataFrame(rows, columns=["ym", "adj", "raw", "vol"])
    return df.drop_duplicates("ym").set_index("ym").sort_index()


def ranking_at(data, months, sp, m):
    """按 as-of 月份 m 的 12 个月动量排名，返回 (前10 DataFrame, 排名池大小)"""
    if m not in months:
        return None, 0
    i = months.index(m)
    if i < 12:
        return None, 0
    base = months[i - 12]
    rows = []
    live = members_at(m)          # 当时属于标普 500 的股票
    for tk, df in data.items():
        if tk == "SPY":
            continue
        if tk not in live:        # 排名日还没纳入的股票不能入选
            continue
        if base not in df.index or m not in df.index:
            continue
        win = df.loc[base:m]
        if len(win) != 13:                              # 13 个月必须连续
            continue
        ratio = (win["adj"] / win["adj"].shift(1)).dropna()
        if len(ratio) < 12 or ratio.max() > 8 or ratio.min() < 1 / 8:
            continue                                    # 剔除代码复用/拆股异常
        px = df.at[m, "raw"]
        if px < MIN_PRICE:
            continue
        seg = win.iloc[:-1]
        dv = (seg["raw"] * seg["vol"]).mean()
        if dv < MIN_DV:
            continue
        rows.append({"ticker": tk, "ret12": df.at[m, "adj"] / df.at[base, "adj"] - 1,
                     "price": px, "dv": dv})
    if not rows:
        return None, 0
    q = pd.DataFrame(rows).merge(sp, on="ticker", how="left")
    q = q.sort_values("ret12", ascending=False).reset_index(drop=True)
    q["rank"] = q.index + 1
    return q, len(q)


def select_holdings(q):
    """前 3 名 + 行业约束，返回 [(row, weight), ...]"""
    picks, sec_cnt = [], {}
    for _, r in q.iterrows():
        if len(picks) >= FINAL_N:
            break
        s = r["sector"] if isinstance(r["sector"], str) else "Unknown"
        if sec_cnt.get(s, 0) >= 2:
            continue
        picks.append(r)
        sec_cnt[s] = sec_cnt.get(s, 0) + 1
    secs = [p["sector"] for p in picks]
    dup = [s for s, c in pd.Series(secs).value_counts().items() if c >= 2]
    if dup:
        cap, rest = SECTOR_WEIGHT_CAP / 2, 1 - SECTOR_WEIGHT_CAP
        w = [cap if p["sector"] in dup else rest / max(1, len(picks) - 2) for p in picks]
        tot = sum(w)
        w = [x / tot for x in w]
    else:
        w = [1 / len(picks)] * len(picks)
    return list(zip(picks, w))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--rerank", action="store_true")
    args = ap.parse_args()

    today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).date().isoformat()
    print("[1/5] 获取标普500 成分股 ...", flush=True)
    sp = fetch_sp500()
    tickers = sp.ticker.tolist()
    # 补上排名时需要的历史时点成员（当前名单可能新增/剔除过）
    try:
        _prev_y = dt.datetime.now(dt.timezone.utc).year - 1
        for _ym in ("%d-12" % _prev_y, "%d-01" % _prev_y):
            tickers += [t for t in members_at(_ym) if t not in tickers]
    except Exception as _e:
        print("      WARN 时点成分表不可用：%s" % _e, flush=True)
    tickers = list(dict.fromkeys(tickers))
    if args.limit:
        tickers = tickers[: args.limit]
    print(f"      {len(tickers)} 只", flush=True)

    # ---- 增量模式：同一自然月内排名不会变 ----
    # 只刷新 SPY 收盘价判定均线开关，其余沿用上一条记录。
    # 500 只股票重拉两遍约 15 分钟 → 这里约 20 秒。强制重排用 --rerank。
    this_month = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).strftime("%Y-%m")
    hist_prev = []
    _hp = os.path.join("output", "signal_history.json")
    if os.path.exists(_hp):
        try:
            hist_prev = json.load(open(_hp, encoding="utf-8"))
        except Exception as e:
            print("FATAL: 信号历史不可读，禁止以空历史继续（随后会覆盖写回）：%s" % e,
                  file=sys.stderr)
            sys.exit(1)
    if (hist_prev and hist_prev[0].get("month") == this_month
            and hist_prev[0].get("picks") and hist_prev[0].get("official")
            and "--rerank" not in sys.argv):
        print("[增量] 本月排名已存在，只刷新均线开关…", flush=True)
        spy_bars = fetch_history("SPY")
        if spy_bars and len(spy_bars) >= 14:
            spy_df = month_end_series(spy_bars)
            ma10 = spy_df["raw"].iloc[-10:].mean()
            spy_px = spy_df["raw"].iloc[-1]
            trend_on = bool(spy_px >= ma10)
            exposure = 1.0 if trend_on else 0.5
            rec = dict(hist_prev[0])
            rec.update({
                "date": today,
                "trend": "满仓" if trend_on else "半仓",
                "exposure": round(float(exposure), 3),
                "spy": round(float(spy_px), 2),
                "ma": round(float(ma10), 2),
                "action": "本月不换仓：持有 %s 年度组合（基准 %s）；大盘%s 10 月均线（%s %s %s），%s" % (
                    rec.get("official_year", ""), rec.get("official_month", ""),
                    "在" if trend_on else "跌破", "≥" if trend_on else "<",
                    "{:,.0f}".format(spy_px), "{:,.0f}".format(ma10),
                    "维持满仓" if trend_on else "整体仓位降至 50%"),
                "incremental": True,
            })
            with open(_hp, "w", encoding="utf-8") as f:
                json.dump([rec] + hist_prev[1:], f, ensure_ascii=False)
            os.makedirs(os.path.join("docs", "data"), exist_ok=True)
            with open(os.path.join("docs", "data", "signal.json"), "w", encoding="utf-8") as f:
                json.dump(rec, f, ensure_ascii=False)
            print("      标普 {:,.2f} / 10 月均线 {:,.2f} → {}".format(spy_px, ma10, rec["trend"]),
                  flush=True)
            return 0
        print("      SPY 获取失败，回退到全量重排", flush=True)

    print("[2/5] 拉取行情（新浪主源 + Yahoo 交叉核对）...", flush=True)
    yahoo_ok = market_data.probe_yahoo()
    market_data.reset_stats()
    print(f"      Yahoo 可达: {yahoo_ok}", flush=True)
    data, fail = {}, []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_history, t): t for t in tickers + ["SPY"]}
        for i, fu in enumerate(as_completed(futs), 1):
            t = futs[fu]
            try:
                r, _src = market_data.get_history(t, yahoo_ok, yahoo_ok)
            except Exception:
                r, _src = None, None
            if r and len(r) >= 14:
                # 与回测同一套除权来源：market_data 拿原始序列，再用 splits.json 统一复权
                try:
                    import datafeed as _df
                    _bars = {x[0]: (x[1], x[2]) for x in r}
                    _fixed = _df._reapply(t, _bars)
                    if _fixed:
                        _vol = {x[0]: (x[3] if len(x) > 3 else 0) for x in r}
                        r = [[ym, v[0], v[1], _vol.get(ym, 0)] for ym, v in _fixed.items()]
                except Exception:
                    pass
                data[t] = month_end_series(r)
            else:
                fail.append(t)
            if i % 100 == 0:
                print(f"      {i}/{len(tickers)+1}  用时 {time.time()-t0:.0f}s", flush=True)

    print(f"      成功 {len(data)-1} / 失败 {len(fail)}", flush=True)
    market_data.save_splits()
    try:
        import datafeed
        sz = datafeed.save_panel(data)
        print(f"      面板已导出 {sz/1048576:.1f} MB（供净值/逐年记录复用）", flush=True)
    except Exception as e:
        print(f"WARN: 面板导出失败 {e}", flush=True)

    print(f"      数据质量 {market_data.STATS}", flush=True)
    if market_data.QUARANTINE:
        print(f"      两源不一致已隔离 {len(market_data.QUARANTINE)} 只: "
              + ", ".join(list(market_data.QUARANTINE)[:12]), flush=True)
    if "SPY" not in data:
        print("ERROR: SPY 行情获取失败", file=sys.stderr)
        sys.exit(1)
    if len(data) - 1 < 0.5 * len(tickers):
        print(f"ERROR: 行情成功率过低 ({len(data)-1}/{len(tickers)})", file=sys.stderr)
        sys.exit(1)

    print("[3/5] 计算动量排名（当月 + 上一年 12 月）...", flush=True)
    months = sorted(data["SPY"].index)
    latest = months[-1]

    q_now, pool = ranking_at(data, months, sp, latest)
    if q_now is None:
        print("ERROR: 排名结果为空", file=sys.stderr)
        sys.exit(1)

    # ---- 正式持仓：以「上一年 12 月」为基准，一次锁定、全年不再变 ----
    official_month = official_month_for(latest)

    # 已锁定过就沿用，绝不重算（否则数据微小修订会让持仓漂移）
    locked = None
    try:
        if os.path.exists("output/signal_history.json"):
            _h = json.load(open("output/signal_history.json", encoding="utf-8"))
            for _r in _h:
                if _r.get("official_month") == official_month and _r.get("official"):
                    locked = _r["official"]
                    break
    except Exception as e:
        print("FATAL: 年度锁定记录不可读，禁止降级为重算：%s" % e, file=sys.stderr)
        sys.exit(1)

    if locked:
        class _P(dict):
            def __getitem__(self, k):
                return dict.__getitem__(self, k)
        official = []
        for p in locked:
            row = {"ticker": p["ticker"], "name": p.get("name", p["ticker"]),
                   "sector": p.get("sector", ""), "rank": p.get("rank", 0),
                   "ret12": p.get("ret12", 0.0)}
            official.append((row, p.get("weight", 1 / len(locked))))
        print(f"      正式持仓已锁定（{official_month}），沿用不重算", flush=True)
    else:
        q_off, _ = ranking_at(data, months, sp, official_month)
        if q_off is None:
            # 数据不足时绝不退回当月：那会把「上一年 12 月锁定」悄悄改成
            # 「本月锁定」，直接改变全年持仓基准。
            print("FATAL: %s 排名数据不足，禁止退回当月重算年度锁定" % official_month,
                  file=sys.stderr)
            sys.exit(1)
        official = select_holdings(q_off)

    preview = select_holdings(q_now)

    # ---- 趋势开关 ----
    spy = data["SPY"]
    ma10 = spy["raw"].iloc[-10:].mean()
    spy_px = spy["raw"].iloc[-1]
    trend_on = bool(spy_px >= ma10)
    exposure = 1.0 if trend_on else 0.5

    print(f"      当月排名池 {pool} 只；正式持仓基准 {official_month}", flush=True)

    out = pd.DataFrame([{
        "名次": int(p["rank"]), "代码": p["ticker"], "公司": str(p["name"])[:40],
        "行业": p["sector"], "过去12月涨幅": round(float(p["ret12"]), 4),
        "股价": round(float(p["price"]), 2),
        "策略内权重": round(float(wi), 4),
        "占总资产(按30%仓位)": round(float(wi) * exposure * 0.30, 4),
    } for p, wi in preview])
    out.to_csv("output/current_picks.csv", index=False, encoding="utf-8-sig")
    q_now.head(50).to_csv("output/current_picks_full.csv", index=False, encoding="utf-8-sig")

    # ---- 本期该做什么 ----
    this_year = int(latest[:4])
    is_rebalance_month = latest.endswith("-12")
    acts = []
    if is_rebalance_month:
        acts.append(f"⚠️ 本月末为年度换仓日：按当月前 3 名换仓（{', '.join(p['ticker'] for p, _ in preview)}）")
    else:
        acts.append(f"本月不换仓：持有 {this_year} 年度组合（基准 {official_month}）")
    if not trend_on:
        acts.append(f"大盘跌破 10 月均线（{spy_px:,.0f} < {ma10:,.0f}），整体仓位降至 50%")
    else:
        acts.append(f"大盘在 10 月均线上方（{spy_px:,.0f} ≥ {ma10:,.0f}），维持满仓")
    action = "；".join(acts)

    print("[4/5] 生成报告 ...", flush=True)
    os.makedirs("output/monthly", exist_ok=True)
    runner = "GitHub Actions" if os.environ.get("GITHUB_ACTIONS") else "本地"
    sha = (os.environ.get("GITHUB_SHA") or "local")[:7]

    lines = [
        f"# 月度信号 · {latest}", "",
        f"> 生成时间 {today} ｜ 数据截至 {latest} ｜ 排名池 {pool} 只",
        f"> 运行环境 {runner} ｜ 代码版本 {sha}", "",
        "## 本月动作", "",
        f"**{action}**", "",
        "## 大盘开关", "",
        f"- SPY 最新收盘：**{spy_px:,.2f}** ｜ 10 月均线：**{ma10:,.2f}**",
        f"- 状态：**{'满仓' if trend_on else '半仓'}** → 目标仓位 {exposure*100:.0f}%", "",
        f"## 正式持仓（{official_month} 锁定，本年度有效）", "",
        "| # | 代码 | 公司 | 行业 | 基准涨幅 | 策略内权重 | 占总资产 |",
        "|---|---|---|---|---|---|---|",
    ]
    for i_off, (p, wi) in enumerate(official, 1):
        lines.append(f"| {i_off} | **{p['ticker']}** | {str(p['name'])[:24]} | {p['sector']} "
                     f"| +{p['ret12']*100:.0f}% | {wi*100:.0f}% | {wi*exposure*0.30*100:.1f}% |")
    lines += ["", "## 若现在重排（参考，不据此换仓）", "",
              "| # | 代码 | 行业 | 12月涨幅 |", "|---|---|---|---|"]
    for _, p in q_now.head(TOPN_LIST).iterrows():
        lines.append(f"| {int(p['rank'])} | {p['ticker']} | {p['sector']} | +{p['ret12']*100:.0f}% |")
    lines += ["", "## 纪律", "",
              "- 换仓日：每年 12 月最后一个交易日；其余月份只看开关，不动持仓",
              "- 策略总仓位 ≤ 股票资产的 30%，单只 ≤ 总资产 10%",
              "- 不设个股止损；只看大盘开关",
              "", "---", "", "由 GitHub Actions 自动生成，仅供研究，不构成投资建议。"]

    path = f"output/monthly/{latest}.md"
    for p_ in (path, "output/monthly/latest.md"):
        with open(p_, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
    print("\n".join(lines[:26]))

    # ---- 结构化信号 ----
    def pack(picks):
        return [{"rank": i_, "ticker": p["ticker"], "name": str(p["name"])[:40],
                 "sector": p["sector"], "ret12": round(float(p["ret12"]), 4),
                 "weight": round(float(wi), 4)} for i_, (p, wi) in enumerate(picks, 1)]

    # 有效期：正式持仓锁定于 official_month，次年全年有效；
    # 当月排名每月更新，只作参考。
    official_year = int(official_month[:4]) + 1
    rec = {
        "month": latest, "date": today, "official_month": official_month,
        "official_year": official_year,
        "valid_from": f"{official_year}-01-01",
        "valid_to": f"{official_year}-12-31",
        "ranking_month": latest,
        "rebalance_hint": f"{official_year}-12 最后一个交易日",
        "trend": "满仓" if trend_on else "半仓", "exposure": round(float(exposure), 3),
        "spy": round(float(spy_px), 2), "ma": round(float(ma10), 2),
        "action": action,
        "official": pack(official), "picks": pack(preview),
        "bench": [{"rank": int(r["rank"]), "ticker": r["ticker"], "sector": r["sector"],
                   "ret12": round(float(r["ret12"]), 4)} for _, r in q_now.head(TOPN_LIST).iterrows()],
    }

    hist_path = os.path.join("output", "signal_history.json")
    hist = []
    if os.path.exists(hist_path):
        try:
            hist = json.load(open(hist_path, encoding="utf-8"))
        except Exception as e:
            print("FATAL: 信号历史不可读，禁止以空历史覆盖写回：%s" % e,
                  file=sys.stderr)
            sys.exit(1)
    prev = next((h for h in hist if h.get("month") != latest), hist[0] if hist else None)
    if prev is None:
        rec["change"] = "首次生成"
    else:
        msgs = []
        if prev.get("trend") != rec["trend"]:
            msgs.append(f"大盘开关 {prev.get('trend')} → {rec['trend']}")
        if prev.get("official_month") != rec["official_month"]:
            msgs.append(f"年度换仓：{rec['official_month']} 新组合生效")
        rec["change"] = "；".join(msgs) if msgs else "无变化"

    # ---- 实盘跟踪账本 ----
    try:
        import track_record
        prices = {tk: float(df.at[latest, "raw"]) for tk, df in data.items()
                  if tk != "SPY" and latest in df.index}
        tr = track_record.update(official, prices, float(spy_px), latest, today)
        rec["track"] = tr.get("summary", {})
        rec["track_records"] = tr.get("records", [])[-24:]
        print("      跟踪: " + json.dumps(rec["track"], ensure_ascii=False))
    except Exception as e:
        print(f"WARN: 跟踪账本失败 {e}", file=sys.stderr)

    hist = [h for h in hist if h.get("month") != latest]
    hist.insert(0, rec)
    hist.sort(key=lambda x: x.get("month", ""), reverse=True)
    with open(hist_path, "w", encoding="utf-8") as f:
        json.dump(hist, f, ensure_ascii=False, indent=2)

    print("[5/5] 更新看板 ...", flush=True)
    try:
        import dashboard
        dashboard.build(hist)
        print("      看板: output/dashboard.html")
    except Exception as e:
        print(f"WARN: 看板生成失败 {e}", file=sys.stderr)

    if len(fail) > 0.3 * len(tickers):
        print(f"WARN: 失败率过高 {len(fail)}/{len(tickers)}", file=sys.stderr)


if __name__ == "__main__":
    main()
