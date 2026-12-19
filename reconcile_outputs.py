#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""展示输出（净值 / 预览）场次对账：计算结果落后时自动重算。

2026-11-11 复盘：quotes 有独立的状态驱动对账，但「净值 / 预览」没有。
后果是 ranking 一旦因收盘 bar 未结算而失败（线上实测 19 只标的报
`Closing bar not settled` → `Incomplete current universe context`），
整条输出链就此停住，页面「净值截至」连续 4 天停在 11-06，而所有
quotes 对账都显示「数据已齐」。唯一能救它的只有下一次 push 或人工派发。

直接读取浏览器使用的 Turso 端点，核对 A/B 的净值与预览。
仅对已结算报价核对四项结果。

限流（纯函数，可离线测试）
  · 冷却 30 分钟（心跳 20 分钟一拍，避免每拍都撞同一次未结算的数据源）
  · 同一 UTC 日最多 6 次 workflow_dispatch 重算，防止无限自激
  · 在途运行一律阻断
  · 收盘后结果持续落后：收盘快照源时间起 45 分钟后，每 30 分钟重采一次
    收盘快照（采集成功会接力重算），本场最多 5 次。2026-12-18 的收盘价在
    收盘后数小时内被行情源多次修订，原先「每日一次」的复核等不到最终值，
    净值停更近 6 小时。

用法
  python reconcile_outputs.py --gate        # CI：写 $GITHUB_OUTPUT
  python reconcile_outputs.py --self-test   # 离线演练，不联网
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys

import reconcile_sessions as rs

UTC = dt.timezone.utc
MAX_RECOMPUTE_PER_DAY = 6
RECOMPUTE_COOLDOWN_MIN = 30
CLOSE_SETTLE_MIN = 90
MAX_CLOSE_RECOLLECT = 5
CLOSE_RECOLLECT_MIN = 45
# 行情快照（workflow_dispatch 触发）采集成功后显式接力派发的运行，标题带此后缀。
RELAYED_TITLE = " · quotes"
OUTPUT_KEYS = ("quotes", "preview", "b/preview", "equity", "b/equity")


def read_outputs(cloud_url=rs.SITE_CLOUD, timeout=20):
    """一次 pipeline 查询取回展示输出；返回 {key: payload dict}。"""
    cfg = rs._urlopen_json(
        cloud_url + ("&" if "?" in cloud_url else "?") +
        "nocache=" + str(int(dt.datetime.now(UTC).timestamp())), timeout=timeout)
    endpoints = cfg.get("endpoints") or []
    ep = next((e for e in endpoints
               if e.get("type") == "turso" and e.get("url") and e.get("key")), None)
    if not ep:
        raise RuntimeError("公开配置缺少 Turso 备库端点")
    # OUTPUT_KEYS 是模块内硬编码常量，直接内联可避开 libsql args 的类型差异。
    literals = ",".join("'" + k.replace("'", "''") + "'" for k in OUTPUT_KEYS)
    body = {"baton": None, "requests": [
        {"type": "execute", "stmt": {
            "sql": "select key,payload from site_dataset where key in (%s)"
                   % literals, "args": []}},
        {"type": "close"}]}
    raw = rs._urlopen_json(
        ep["url"] + "/v2/pipeline", data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + ep["key"],
                 "Content-Type": "application/json"}, timeout=timeout)
    item = (raw.get("results") or [])[0]
    if not item or item.get("type") != "ok":
        raise RuntimeError("备库展示输出查询返回失败")
    rows = ((item.get("response") or {}).get("result") or {}).get("rows") or []
    out = {}
    for key, payload in rows:
        k = key.get("value") if isinstance(key, dict) else key
        v = payload.get("value") if isinstance(payload, dict) else payload
        try:
            out[str(k)] = json.loads(v) if isinstance(v, str) else (v or {})
        except (ValueError, TypeError):
            out[str(k)] = {}
    return out


def closed_session_passed(quotes, now):
    """备库这份盘中报价所属场次已经收盘并过了结算宽限。"""
    target = str((quotes or {}).get("session") or "")
    if not target:
        return False
    try:
        import trading_window as tw
        latest = tw.latest_closed_session(now, tw.load_calendar())
    except Exception:                        # noqa: BLE001
        return False
    return bool(latest and latest["session"] == target
                and now >= latest["close"] + dt.timedelta(minutes=CLOSE_SETTLE_MIN))


def evaluate(quotes, outputs, now=None):
    """Detect missing/outdated A/B consumer outputs for a usable snapshot."""
    q = quotes or {}
    target = str(q.get("session") or "")
    version = q.get("version")
    quote_stamp = rs._parse(q.get("ts"))
    intraday = q.get("intraday") is True
    preview = outputs.get("preview") or {}
    result = {"need_recompute": False, "target_session": target,
              "preview_session": preview.get("session") or "", "phase": "intraday" if intraday else "close"}
    if not target or not version:
        return {**result, "reason": "行情场次或版本未知"}
    if intraday:
        # 备库同步只在收盘行情与净值/排名对齐时才放行收盘报价；主库已有收盘报价
        # 而净值没算出来时，备库会一直停在该场次的盘中版。此时若判「等待收盘报价」，
        # 就与备库闸门互相等到下一次偶然的定时运行为止。
        if closed_session_passed(q, now or dt.datetime.now(UTC)):
            return {**result, "need_recompute": True,
                    "reason": "场次已收盘结算，备库仍是盘中报价，净值/排名未按收盘报价重算"}
        return {**result, "reason": "等待收盘报价"}
    missing = []
    for key in OUTPUT_KEYS[1:]:
        row = outputs.get(key) or {}
        day = row.get("session") if key.endswith("preview") else (row.get("today") or {}).get("session")
        stamp = rs._parse(row.get("source_as_of") or row.get("as_of_ts"))
        if (row.get("quote_version") != version and not (day and stamp and quote_stamp and
                (day > target or (day == target and stamp > quote_stamp)))):
            missing.append(key)
    return {**result, "need_recompute": bool(missing),
            "reason": "展示结果待更新：" + ", ".join(missing) if missing else "四项结果已对应报价版本"}


def dispatch_allowed(runs, now, cooldown_min=RECOMPUTE_COOLDOWN_MIN,
                     cap=MAX_RECOMPUTE_PER_DAY):
    """在途 / 冷却 / 当日次数上限；runs 为 gh run list 的 JSON 列表。"""
    now = rs._parse(now)
    if runs is None:
        return True, "无运行记录，允许重算"
    day_start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    active = 0
    for r in runs or []:
        if str(r.get("status") or "").lower() in (
                "in_progress", "queued", "pending", "waiting"):
            return False, "净值重算仍在途"
        created = rs._parse(r.get("createdAt"))
        if created is None:
            continue
        age_min = (now - created).total_seconds() / 60
        # 接力派发不算本机制的重试：否则每 20 分钟一次的补采会把当日上限吃光，
        # 真正失败的那次收盘重算反而没有重试额度。
        if str(r.get("displayTitle") or "").endswith(RELAYED_TITLE):
            continue
        if 0 <= age_min < cooldown_min:
            return False, "重算冷却期内（%.0f 分钟 < %d）" % (age_min, cooldown_min)
        if created.astimezone(UTC) >= day_start:
            active += 1
    if active >= cap:
        return False, "当日已重算 %d 次，达上限 %d（等数据源结算）" % (active, cap)
    return True, "允许重算（当日已 %d 次）" % active


def closing_recollect(session, quote_stamp, now, runs):
    """收盘结果落后时给出重采收盘快照的 as_of；不该重采时返回空串和原因。

    runs 为 quotes.yml 的 workflow_dispatch 运行（gh run list JSON）。
    """
    if not session or quote_stamp is None:
        return "", "无收盘快照时间，不重采"
    age_min = (now - quote_stamp).total_seconds() / 60
    if age_min < CLOSE_RECOLLECT_MIN:
        return "", "收盘后 %.0f 分钟，等待数据源结算" % age_min
    try:
        import trading_window as tw
        latest = tw.latest_closed_session(now, tw.load_calendar())
    except Exception:                        # noqa: BLE001
        return "", "交易日历不可用，不重采"
    if not latest or latest["session"] != session:
        return "", "收盘场次已过补采窗口"
    as_of = (latest["close"] + dt.timedelta(minutes=tw.CLOSING_AS_OF_MIN)).isoformat()
    if runs is None:
        return as_of, "无运行记录，允许收盘重采"
    stamps = []
    for r in runs or []:
        if str(r.get("status") or "").lower() in (
                "in_progress", "queued", "pending", "waiting"):
            return "", "行情快照补采仍在途"
        if "backfill-closing" not in str(r.get("displayTitle") or ""):
            continue
        created = rs._parse(r.get("createdAt"))
        if created is not None and created >= quote_stamp:
            stamps.append(created)
    if stamps and (now - max(stamps)).total_seconds() / 60 < RECOMPUTE_COOLDOWN_MIN:
        return "", "收盘重采冷却期内（%d 分钟）" % RECOMPUTE_COOLDOWN_MIN
    if len(stamps) >= MAX_CLOSE_RECOLLECT:
        return "", "本场收盘已重采 %d 次，达上限 %d" % (len(stamps), MAX_CLOSE_RECOLLECT)
    return as_of, "允许收盘重采（本场已 %d 次）" % len(stamps)


def _recent_runs(workflow="live-strategy.yml"):
    """只统计本机制派发的 workflow_dispatch 运行。"""
    try:
        out = subprocess.run(
            ["gh", "run", "list", "--workflow", workflow, "--event",
             "workflow_dispatch", "--limit", "30", "--json", "status,createdAt,displayTitle"],
            check=False, capture_output=True, text=True, timeout=30).stdout.strip()
        return json.loads(out or "[]")
    except Exception:                        # noqa: BLE001
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gate", action="store_true", help="写 $GITHUB_OUTPUT")
    ap.add_argument("--quotes-json", help="离线演练：quotes JSON")
    ap.add_argument("--preview-json", help="离线演练：preview JSON")
    ap.add_argument("--no-history", action="store_true")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return self_test()

    now = dt.datetime.now(UTC)
    result = {"need_recompute": False, "target_session": "",
              "preview_session": "", "reason": "", "source": "turso-http",
              "dispatch_allowed": False, "dispatch_reason": "",
              "recollect": "", "recollect_reason": ""}
    try:
        if args.quotes_json and args.preview_json:
            from pathlib import Path
            q = json.loads(Path(args.quotes_json).read_text(encoding="utf-8"))
            p = json.loads(Path(args.preview_json).read_text(encoding="utf-8"))
            result["source"] = "fixture"
        else:
            data = read_outputs()
            q, p = data.get("quotes") or {}, data
        result.update(evaluate(q, p, now))
    except Exception as exc:                 # noqa: BLE001
        # 和场次对账一致：监控链路抖动绝不变成红色运行或假告警。
        result["reason"] = "输出对账不可用，fail-open 不派发：%s" % str(exc)[:160]
        result["source"] = "unavailable"
        result["warning"] = str(exc)[:200]

    if result["need_recompute"]:
        runs = None if args.no_history else _recent_runs()
        allowed, why = dispatch_allowed(runs, now)
        result["dispatch_allowed"] = allowed
        result["dispatch_reason"] = why
        if not allowed:
            result["reason"] += "；" + why
        if result.get("phase") == "close" and result["source"] != "unavailable":
            # 收盘场次落后时优先重采快照：采集成功会接力重算，修订过的收盘价也
            # 只有重采才能拿到。重采被限流挡住时仍走上面的直接重算。
            result["recollect"], result["recollect_reason"] = closing_recollect(
                result["target_session"], rs._parse(q.get("ts")), now,
                None if args.no_history else _recent_runs("quotes.yml"))
    else:
        result["dispatch_reason"] = "输出已齐或数据不可用"

    result["evaluated_at"] = now.replace(microsecond=0).isoformat()
    print(json.dumps(result, ensure_ascii=False))
    if args.gate:
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a", encoding="utf-8") as fh:
                for key in ("need_recompute", "dispatch_allowed", "target_session",
                            "preview_session", "reason", "source", "phase",
                            "recollect", "recollect_reason"):
                    fh.write("%s=%s\n" % (key, str(result.get(key, "")).replace("\n", " ")))
    return 0


def self_test():
    now = dt.datetime.fromisoformat("2026-11-10T22:00:00+00:00")
    close = {"session": "2026-11-10", "version": "v1", "intraday": False}
    stamp = dt.datetime.fromisoformat("2026-11-10T21:00:00+00:00")
    live = {**close, "intraday": True, "ts": "2026-11-10T21:55:00Z", "fresh_until": "2026-11-10T22:15:00Z"}
    current = {key: {"quote_version": "v1"} for key in OUTPUT_KEYS[1:]}
    cases = [
        ("收盘版但结果缺失", close, {}, True),
        ("四项收盘结果齐全", close, current, False),
        ("盘中版不重算", live, {}, False),
        ("过期盘中版等待下次行情", {**live, "fresh_until": "2026-11-10T21:59:00Z"}, {}, False),
        ("收盘未结算的盘中版不重算", {**live, "ts": "2026-11-10T20:55:00Z"}, {}, False),
        ("行情缺场次不误判", {}, current, False),
    ]
    failed = []
    for label, q, p, expect in cases:
        got = evaluate(q, p, now)
        if got["need_recompute"] != expect:
            failed.append("%s expect=%s got=%s" % (label, expect, got))
    if dispatch_allowed([{"status": "in_progress"}], now)[0]:
        failed.append("在途运行不应派发")
    if dispatch_allowed([{"status": "completed",
                          "createdAt": "2026-11-10T21:50:00Z"}], now)[0]:
        failed.append("冷却期内不应派发")
    many = [{"status": "completed", "createdAt": "2026-11-10T%02d:00:00Z" % h}
            for h in (1, 3, 5, 7, 9, 11, 13)]
    if dispatch_allowed(many, now)[0]:
        failed.append("超过当日上限仍派发")
    if not dispatch_allowed([], now)[0]:
        failed.append("干净历史应允许派发")
    recollect = [
        ("收盘未满 45 分钟不重采", "2026-11-10", stamp, stamp + dt.timedelta(minutes=44), [], ""),
        ("满 45 分钟允许重采", "2026-11-10", stamp, stamp + dt.timedelta(minutes=46), [], "2026-11-10T21:17"),
        ("重采后 30 分钟内不再派发", "2026-11-10", stamp, stamp + dt.timedelta(minutes=50),
         [{"status": "completed", "createdAt": "2026-11-10T21:47:00Z",
           "displayTitle": "行情快照 backfill-closing"}], ""),
        ("冷却期满再次重采", "2026-11-10", stamp, stamp + dt.timedelta(minutes=78),
         [{"status": "completed", "createdAt": "2026-11-10T21:47:00Z",
           "displayTitle": "行情快照 backfill-closing"}], "2026-11-10T21:17"),
        ("在途运行阻断", "2026-11-10", stamp, now,
         [{"status": "in_progress", "createdAt": "2026-11-10T21:47:00Z"}], ""),
        ("本场上限 5 次", "2026-11-10", stamp, now,
         [{"status": "completed", "createdAt": "2026-11-10T2%d:00:00Z" % m,
           "displayTitle": "行情快照 backfill-closing"} for m in (1, 2, 3, 4, 5)], ""),
        ("上一场次的补采不占本场额度", "2026-11-10", stamp, now,
         [{"status": "completed", "createdAt": "2026-11-09T21:47:00Z",
           "displayTitle": "行情快照 backfill-closing"}], "2026-11-10T21:17"),
        ("场次已过补采窗口", "2026-11-09", stamp, now, [], ""),
    ]
    for label, session, at, when, runs, expected in recollect:
        got = closing_recollect(session, at, when, runs)[0]
        if not got.startswith(expected):
            failed.append("%s expect=%s got=%s" % (label, expected, got))
    print(json.dumps({"self_test": "FAIL" if failed else "OK",
                      "cases": len(cases) + 4 + len(recollect), "failed": failed},
                     ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    sys.exit(main())
