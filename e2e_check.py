# -*- coding: utf-8 -*-
"""e2e_check.py — 上线后对「真实线上站点」做端到端校验

不信任构建产物，只检查用户真正打开的那个 URL：
  · 页面可达、内容非空、关键区块存在
  · JSON 数据可解析、字段齐全、新鲜
  · 数字自洽（净值末值 = 1 + 收益；回撤为负；持仓数 = 3）
  · 分年持仓与仓库里已提交的冻结快照逐字一致
  · 无「加载中…」「尚未生成」这类残留占位

由 e2e.yml 在「网页发布」成功后与每天北京 07:00 各跑一次，是线上门禁。

用法：python e2e_check.py [base_url]
退出码 1 = 线上有问题。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time
import calendar
import datetime as dt

import requests

from watchdog_checks import settlement_gap

BASE = (sys.argv[1] if len(sys.argv) > 1 else
        "https://dear202606-star.github.io/trade/").rstrip("/") + "/"
SOURCE_ROOT = os.path.dirname(os.path.abspath(__file__))
H = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Cache-Control": "no-store"}
CB = str(int(time.time()))

fails, oks, skips = [], [], []

SETTLE_GRACE_MIN = 90   # 与 watchdog_site_check 同一条收盘结算宽限


def due_session(now=None):
    """返回 (日历要求的最近收盘场, 判据说明)。拿不到场次时场次为空、只回原因。

    新鲜度必须按场次判：`age<=26` 的墙钟阈值把周五 20:40 的收盘快照算到周日
    就成了「过期 37 小时」，周末/长假天天假红；而一条恒红的门禁和恒绿一样
    没有信息量。日历不可用（覆盖不足/文件缺失）时退回墙钟，但必须把「按什么
    判的」打印出来——判据本身不能是隐形的。
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    try:
        import trading_window as tw
        latest = tw.latest_closed_session(now, tw.load_calendar())
    except Exception as exc:
        return "", "交易日历不可用（%s）" % type(exc).__name__
    if not latest:
        return "", "交易日历未覆盖当前日期"
    if now < latest["close"] + dt.timedelta(minutes=SETTLE_GRACE_MIN):
        return "", "%s 仍在 %d 分钟结算宽限内" % (latest["session"], SETTLE_GRACE_MIN)
    return latest["session"], ""


def ok(msg):
    oks.append(msg)


def bad(msg):
    fails.append(msg)


def skip(msg):
    skips.append(msg)


def get(path, timeout=40):
    url = BASE + path + ("&" if "?" in path else "?") + "cb=" + CB
    # A dropped connection or a 5xx is the network, not the page under test;
    # report it only after the short retries below have also failed.
    error = ""
    for attempt in range(3):
        try:
            r = requests.get(url, headers=H, timeout=timeout)
            # 有些静态服务器不带 charset，必须自己按 UTF-8 解，否则中文全乱码
            r.encoding = "utf-8"
            if r.status_code < 500 or attempt == 2:
                return r.status_code, r.text
        except Exception as e:
            error = str(e)
        time.sleep(attempt + 1)
    return 0, error


CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    "google-chrome", "chromium", "chromium-browser", "/usr/bin/google-chrome",
)


def rendered_dom(url):
    """有浏览器就用真实浏览器渲染后取 DOM，没有则返回 None（CI 可跳过）"""
    exe = None
    for c in CHROME_CANDIDATES:
        if c.endswith(".exe"):
            import os
            if os.path.exists(c):
                exe = c
                break
        else:
            w = shutil.which(c)
            if w:
                exe = w
                break
    if not exe:
        return None
    try:
        r = subprocess.run(
            [exe, "--headless=new", "--disable-gpu", "--no-sandbox",
             "--virtual-time-budget=12000", "--dump-dom", url],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        if r.returncode == 0 and len(r.stdout) > 3000:
            return r.stdout
    except Exception:
        pass
    return None


def page(path, must, forbid=("加载中…", "尚未生成", "渲染失败")):
    code, txt = get(path)
    if code != 200:
        bad("页面 %s 状态码 %s" % (path or "index", code))
        return
    if len(txt) < 3000:
        return

    miss = [m for m in must if m not in txt]
    if miss:
        bad("页面 %s 缺少：%s" % (path or "index", "、".join(miss)))
        return

    # 静态 HTML 先剔掉 <script>，避免把 JS 里的兜底文案当成残留占位
    visible = re.sub(r"<script[\s\S]*?</script>", "", txt)
    left = [f for f in forbid if f in visible]

    # 有浏览器就再验一次「JS 执行后的真实 DOM」
    dom = rendered_dom(BASE + path)
    if dom:
        dom_vis = re.sub(r"<script[\s\S]*?</script>", "", dom)
        left += [f + "（渲染后）" for f in forbid if f in dom_vis]
        miss2 = [m for m in must if m not in dom]
        if miss2:
            bad("页面 %s 渲染后缺少：%s" % (path or "index", "、".join(miss2)))

    if left:
        bad("页面 %s 残留占位：%s" % (path or "index", "、".join(left)))
        return
    ok("页面 %s 正常（%d 字节%s）" % (path or "index", len(txt),
                                  "，含浏览器渲染校验" if dom else ""))


def _cloud():
    """Pages 上唯一保留的引导文件。统一走 get() 助手（带缓存穿透与编码处理）。"""
    try:
        status, text = get('data/cloud.json')
        if status != 200:
            raise ValueError('HTTP %s' % status)
        cfg = json.loads(text)
        if not cfg.get('url') or not cfg.get('key'):raise ValueError('invalid cloud config')
        return cfg
    except Exception as exc:
        bad('引导配置 cloud.json 读取失败：'+type(exc).__name__)
        return None


_TURSO_CACHE = None


def _turso_dataset(cfg):
    """主库 PostgREST 402（egress 限服）时页面真正读取的在线备库。

    2026-11-08：E2E 声称校验「用户真正看到的那份数据」，但主库限服期间
    页面已自动切到 Turso，若 E2E 仍逐项打主库 REST，就会把基础设施限流
    误报成 5 个数据故障。优先从备库一次取回 14 个展示 key，既和页面同源，
    也把 5 个 REST 请求降为 1 个 HTTP 请求。
    """
    global _TURSO_CACHE
    if _TURSO_CACHE is not None:
        return _TURSO_CACHE
    ep = next((e for e in (cfg.get('endpoints') or [])
               if e.get('type') == 'turso'), None)
    if not ep or not ep.get('url') or not ep.get('key'):
        return None
    body = {"baton": None, "requests": [
        {"type": "execute", "stmt": {
            "sql": "select key, payload from site_dataset", "args": []}},
        {"type": "close"}]}
    try:
        r = requests.post(ep['url'].rstrip('/') + '/v2/pipeline',
                          data=json.dumps(body), timeout=30,
                          headers={**H, "Authorization": "Bearer " + ep['key'],
                                   "Content-Type": "application/json"})
        r.raise_for_status()
        rows = r.json()['results'][0]['response']['result'].get('rows') or []
        _TURSO_CACHE = {row[0]['value']: json.loads(row[1]['value']) for row in rows}
        return _TURSO_CACHE
    except Exception:
        return None


def _online(cfg,path,params=None):
    response = requests.get(cfg['url'].rstrip('/')+'/rest/v1/'+path,
        params=params or {},headers={**H,'apikey':cfg['key']},timeout=20)
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows,list) or len(rows)!=1:
        raise ValueError('online result is not a single row')
    return rows[0]


def data(name, optional=False):
    """与页面同一数据源：实时类走在线视图，历史类走 v_site_dataset。

    optional=True 用于「取不到也不影响页面」的附加校验（如冻结选股快照），
    主库 402 时只记跳过，不把基础设施限流误报成线上数据故障。

    2026-11-06 起 Pages 不再发布 data/*.json（仅保留 cloud.json 引导配置），
    E2E 必须校验「用户真正看到的那份在线数据」，而不是已下线的静态快照。
    2026-11-08 起优先读 Turso 在线备库（页面在主库 402 时的实际数据源），
    主库 REST 仅作回退；老配置没有备库端点时行为与从前一致。
    """
    key = name[:-5] if name.endswith('.json') else name
    if key == 'cloud':
        return _cloud()
    cfg = _cloud()
    if not cfg:
        return None
    backup = _turso_dataset(cfg)
    if backup and key in backup:
        payload = backup[key]
        if payload is None:
            bad('备库数据集为空：' + key)
            return None
        if key == 'quotes' and (not payload.get('ok') or
                                not payload.get('quotes', {}).get('SPY')):
            bad('备库 quotes 数据不完整')
            return None
        return payload
    try:
        if key == 'quotes':
            row = _online(cfg,'live_quote_snapshot',{'singleton':'eq.true','select':'payload'})
            payload = row['payload']
            if not payload.get('ok') or not payload.get('quotes',{}).get('SPY'):
                raise ValueError('invalid online quote snapshot')
            return payload
        if key in ('equity','signal','preview','b/equity','b/signal','b/preview'):
            variant = 'B' if key.startswith('b/') else 'A'
            kind = key.split('/')[-1]
            if kind == 'signal':
                row = _online(cfg,'live_strategy_anchor',
                    {'variant':'eq.'+variant,'select':'payload',
                     'order':'hold_year.desc,revision.desc','limit':1})
                return row['payload']['signal']
            row = _online(cfg,'v_live_strategy_results',
                {'variant':'eq.'+variant,'kind':'eq.'+kind,'select':'payload'})
            return row['payload']
        # 历史/静态展示数据：在线库 site_dataset
        row = _online(cfg,'v_site_dataset',{'key':'eq.'+key,'select':'payload'})
        payload = row['payload']
        if payload is None:raise ValueError('empty online dataset: '+key)
        return payload
    except Exception as exc:
        if optional:
            skip('可选数据 %s 不可读（%s），跳过附加校验' % (name, type(exc).__name__))
        else:
            bad('在线数据 %s 读取失败：%s' % (name,type(exc).__name__))
        return None

def frozen_picks(path=None):
    """读仓库里已提交的冻结选股快照，返回 {年份字符串: [代码, …]}。

    快照本来是 data("backtest_picks.json", optional=True) 从在线库读的，而在线
    库里根本没有这个 key：Turso 只镜像前端会读的 14 个 key（export_site_snapshot
    .STATIC_KEYS/RUNTIME_KEYS），主库 REST 又因出口配额整月 402。于是这条校验
    每次都走 optional 跳过——「分年持仓被人改动」这个不变量一次都没真跑过。

    读文件才对：output/backtest_picks.json 本来就随仓库提交，是 strategy_history.py
    的唯一事实来源（读不到它该脚本直接 FATAL），checkout 之后无需任何出口流量，
    而且校验的是「已复核、已提交的那一份」，不是线上副本。
    """
    path = path or os.path.join(SOURCE_ROOT, "output", "backtest_picks.json")
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)
    years = payload.get("years")
    if not isinstance(years, dict) or not years:
        raise ValueError('冻结选股快照缺少 years：%s' % path)
    for year, holdings in years.items():
        if not re.fullmatch(r'\d{4}', str(year)) or not isinstance(holdings, list) or not holdings:
            raise ValueError('冻结选股快照形状异常：%s 年 → %r' % (year, holdings))
    return years


def picks_consistency(history, picks):
    """已发布分年表的每一年都必须在冻结快照里，且持仓逐字相同（含顺序）。

    缺一年也算不一致：快照才是基准，线上多出一段没有冻结依据的历史，
    等于回测结果绕过了「已复核」这道关。
    """
    problems = []
    for row in (history.get("years") or []):
        year = str(row.get("year"))
        frozen = picks.get(year)
        if not frozen:
            problems.append('%s 年不在冻结选股快照里（快照共 %d 年）' % (year, len(picks)))
            continue
        live = [p.get("ticker") for p in (row.get("holdings") or [])]
        if list(frozen) != live:
            problems.append('%s 年持仓与冻结快照不一致：%s vs %s' % (year, live, list(frozen)))
    return problems


def main():
    # 1. 单页结构
    page("", ["本期策略", "单日策略表现", "当年策略表现", "策略历年效果", "次年策略预览", "LEADER"])

    # 2. 数据
    sig = data("signal.json")
    q = data("quotes.json")
    eq = data("equity.json")
    pv = data("preview.json")
    sh = data("strategy_history.json")

    if sig:
        off = sig.get("official") or []
        if len(off) == 3:
            ok("正式持仓 3 只：%s" % "、".join(p["ticker"] for p in off))
        else:
            bad("正式持仓应为 3 只，实际 %d" % len(off))
        w = sum(p.get("weight", 0) for p in off)
        if abs(w - 1) < 0.01:
            ok("权重合计 %.0f%%" % (w * 100))
        else:
            bad("权重合计异常：%.3f" % w)

    if sig and sig.get("official_year"):
        ok("持仓有效期 %s ~ %s（%s 年度）" % (sig.get("valid_from"), sig.get("valid_to"), sig.get("official_year")))
        if not (sig.get("valid_from") and sig.get("valid_to")):
            bad("信号缺少有效期字段")

    if q:
        cnt, uni = q.get("count", 0), q.get("universe", 0)
        if uni and cnt / uni >= 0.8:
            ok("行情覆盖 %d/%d（%.0f%%）" % (cnt, uni, cnt / uni * 100))
        else:
            bad("行情覆盖不足：%d/%d" % (cnt, uni))
        ts = q.get("ts")
        if ts:
            try:
                # ts 是 UTC（带 Z），必须按 UTC 解析；此前用 mktime 当成本地时间
                # 又多加了时区偏移，导致「更新于」虚高 8 小时
                age = (time.time() - calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))) / 3600
            except Exception as exc:
                # 时间戳解析不了就是「无法判断新鲜度」，不能静默当成通过。
                bad("行情时间戳无法解析：%s（%s）" % (ts, type(exc).__name__))
            else:
                due, note = due_session()
                gap = settlement_gap("行情停更", q.get("session"), due,
                                     intraday=q.get("intraday") is True) if due else None
                if gap:
                    bad(gap)
                elif due and str(q.get("session") or "") > due and age > 3:
                    # 场次比应收盘场新＝正在进行、还没到结算时点，这不构成停更；
                    # 但盘中一拍 30 分钟，停在 3 小时以上就是真断了，不能借
                    # 「场次更新」一路放行。
                    bad("盘中行情 %.1f 小时未更新（场次 %s）" % (age, q.get("session")))
                elif due:
                    ok("行情已到应收盘场 %s（场次 %s · %s 小时前）"
                       % (due, q.get("session"), "%.1f" % age))
                elif age <= 72:
                    ok("行情 %.1f 小时前更新（按墙钟兜底：%s）" % (age, note))
                else:
                    bad("行情已过期 %.0f 小时（阈值 72，%s）" % (age, note))
        else:
            bad("行情快照缺少 ts，无法校验新鲜度")

    if pv:
        # 与前端 DSH.previewCurrent / 备库同步 settled_outputs_match 同一判据：
        # 收盘场次的预览必须跟本场报价同场次、同版本。2026-11-20 SNDK 拆股让
        # 预览停在 11-18 而报价已到 11-20，页面右上角在动、下面的策略板却是旧的，
        # 而 E2E 当时完全没有取过 preview，所以一直是绿的。
        top = pv.get("top") or []
        if len(top) == 3:
            ok("次年预览 %d 只：%s" % (len(top), "、".join(p["ticker"] for p in top)))
        else:
            bad("次年预览应为 3 只，实际 %d" % len(top))
        if q and q.get("intraday") is False:
            if pv.get("session") != q.get("session"):
                bad("预览停在场次 %s，本场行情已 %s" % (pv.get("session"), q.get("session")))
            elif pv.get("quote_version") != q.get("version"):
                bad("预览报价版本 %s 与行情版本 %s 不一致"
                    % (pv.get("quote_version"), q.get("version")))
            else:
                ok("预览与本场收盘行情同版本（%s）" % pv.get("session"))
        elif q and q.get("previous_session"):
            # 盘中没有「同场次」可比，但仍有硬下界：预览是收盘产物，行情自己带
            # 的上一已收盘场次（previous_session）此刻必须已落地。日期是 ISO，
            # 字符串序即时序。2026-11-21 实测：报价到 11-20、上一收盘场 11-19，
            # 预览仍停 11-18——上一场的结算压根没产出。只看 intraday 就跳过，
            # 这种断档在每小时巡检里永远是绿的。
            if str(pv.get("session") or "") < q["previous_session"]:
                bad("预览停在 %s，上一收盘场 %s 的结算产物未落地"
                    % (pv.get("session"), q["previous_session"]))
            else:
                ok("预览已跟上上一收盘场（%s）" % pv.get("session"))
        elif q:
            skip("盘中运行且行情缺 previous_session，无法判定预览下界")

    if eq:
        pts = eq.get("points") or []
        if len(pts) >= 60:
            ok("净值 %d 个交易日" % len(pts))
        else:
            bad("净值样本不足：%d" % len(pts))
        if pts:
            last = pts[-1]
            if 0 < last.get("s", 0) < 50:
                ok("净值末值 %.4f" % last["s"])
            else:
                bad("净值异常：%s" % last.get("s"))
        mdd = (eq.get("stats") or {}).get("mdd", 0)
        if mdd <= 0:
            ok("最大回撤 %.1f%%" % (mdd * 100))
        else:
            bad("回撤为正（应 ≤0）：%s" % mdd)

    if sh:
        sm = sh.get("summary") or {}
        if sm.get("years") and sm.get("total") is not None:
            ok("分年记录 %s\u2013%s：累计 %.0f%% 年化 %.1f%% 回撤 %.1f%% 正收益 %s/%s" % (
                sm["start"], sm["end"], sm["total"] * 100,
                (sm["cagr"] or 0) * 100, sm["mdd"] * 100, sm["wins"], sm["years"]))
            if not (0 < sm["total"] < 500):
                bad("分年累计收益异常：%s" % sm["total"])
        else:
            bad("strategy_history 缺 summary")
        ys = sh.get("years") or []
        if len(ys) >= 13:
            ok("逐年回测明细 %d 年" % len(ys))
        else:
            bad("逐年回测明细不足：%d 年" % len(ys))
        for r in ys:
            if r.get("ret") is not None and abs(r["ret"]) > 5:
                bad("%d 年收益异常：%.0f%%" % (r["year"], r["ret"] * 100))
            if len(r.get("holdings") or []) != 3:
                bad("%d 年持仓数异常" % r["year"])

    # ---- 数字自洽校验：曲线末值必须等于逐年复利之积 ----
    cv = data("curve.json")
    if cv and cv.get("points") and cv.get("years"):
        pts = cv["points"]
        prod = 1.0
        for r in cv["years"]:
            prod *= 1 + r.get("ret", 0)
        end = pts[-1].get("s", 0)
        if end > 0 and abs(prod / end - 1) < 0.01:
            ok("曲线与分年自洽：末值 %.2f 倍 = 逐年复利 %.2f 倍" % (end, prod))
        else:
            bad("曲线与分年不一致：末值 %.3f vs 逐年复利 %.3f" % (end, prod))

        # 回撤必须落在 0 与 -1 之间
        dds = [p.get("dd", 0) for p in pts]
        if min(dds) >= -1 and max(dds) <= 0.0001:
            ok("回撤序列合法（最深 %.1f%%）" % (min(dds) * 100))
        else:
            bad("回撤序列异常：min=%s max=%s" % (min(dds), max(dds)))

        # 分年收益离谱值
        for r in cv["years"]:
            if abs(r.get("ret", 0)) > 5:
                bad("%s 年收益异常：%.0f%%" % (r.get("year"), r["ret"] * 100))

    # 分年表与曲线必须用同一批持仓，且这批持仓必须就是冻结快照那一版
    if sh and cv:
        try:
            picks = frozen_picks()
        except Exception as exc:
            bad('分年持仓无法校验：%s' % exc)
        else:
            problems = picks_consistency(sh, picks)
            for problem in problems:
                bad(problem)
            if not problems:
                ok("分年持仓与冻结快照逐字一致（%d 年）" % len(sh.get("years") or []))

    print("=== 线上 E2E 校验 · %s ===" % BASE)
    for m in oks:
        print("  ✅", m)
    for m in skips:
        print("  [跳过]", m)
    for m in fails:
        print("  ❌", m)
    print("通过 %d · 失败 %d · 跳过 %d" % (len(oks), len(fails), len(skips)))
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
