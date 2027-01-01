# 变更日志

## v6.21 ｜ 2027-01-01 ｜ 跨年切换根治：补回年度结转触发器，锚点/复核动态年份

### 断点（2027 年策略无法自动切换）

端到端梳理跨年链路后发现：2026-12 最后一个交易日没有任何东西触发
「选股 → 年度锁定 → 净值 → 历史归档」链路。根因有三处：

1. `monthly-pick.yml` 此前只有 `workflow_dispatch`，没有任何 `schedule`；
   而原本每 2 小时派发它的 pg_cron 作业 `trade-dispatch` 已于 11-06 停掉
   （见 `sql/124`）。于是 `official_locks.json` 停在 2025-12、
   `strategy_history` 停在 2025，2027 年策略无法自动切换。
2. `live_strategy.install_anchors` 写死 `hold_year=2026`，跨年后续航锚点
   缺失，`run_equity` 按当前年份查不到锚点即抛 Missing online annual
   account anchors。
3. `verify_signal.py`（`BASE_YEAR=2026`/`RANK_AT=2025-12`）与
   `research/install_live_account_basis.py`（`hold_year=2026`/`base_year=2026`）
   全部写死年份，跨年后续航复核与基准安装失效。

### 改动

- `.github/workflows/monthly-pick.yml`：补回 `schedule`，工作日美东收盘后
  两条 cron（`30 22 * * 1-5` EDT / `30 21 * * 1-5` EST），与 GITHUB.md
  「每日全量更新」一致。`monthly_pick` 对年度锁定幂等、`strategy_history`
  对已归档年份幂等，每日重复运行不改写历史；12 月末未交付由
  watchdog/reconcile 的 `workflow_dispatch` 补跑兜底。
- `live_strategy.py`：新增 `_anchor_hold_year(equity)`，从站点 `equity.json`
  的 `base_date`（如 `20251231` → 持有 2026）推导持有年度；`install_anchors`
  不再写死 2026，站点换到哪个年度就装哪个年度。
- `verify_signal.py`：`BASE_YEAR`/`RANK_AT`/`PREV`/成分日改为从线上
  `signal.json` 的 `official_month` 动态推导，允许 `VERIFY_RANK_AT` 环境变量
  覆盖（人工复核某一期时用）。
- `research/install_live_account_basis.py`：新增 `_hold_year_from_anchor`，
  从锚点 `equity.base_date` 推导持有年度，`live_ranking_context` 的 `base_year`
  同步用该年度。
- `docs/GITHUB.md`：新增 §7.1「年度结转触发」，记录断点回顾与现状。

### 验证

- 跨年推导断言：`2027-01-02` 官方基准=2026-12 → 持有 2027、归档到 2026；
  `2027-12-31` → 持有 2028；`2028-01-02` → 归档到 2027。逻辑自洽。
- `test_live_strategy.py`：25 passed（含 6 子测试），覆盖 `install_anchors`/
  `calculate_equity`，修改未破坏任何断言。
- `test_verify_locks.py` + `test_e2e_checks.py` + `test_missing_holding_months.py`：
  24 passed（含 6 子测试），年度锁定与端到端校验全绿。
- 全部改动文件 `py_compile` 通过。

## v6.20 ｜ 2026-11-17 ｜ 备库同步放行盘中报价，端到端闭环实证

v6.19 恢复采集后实证：盘中补采 `44110485865` 成功抓到 11-17 实时报价
（`session=2026-11-17, count=510`），但备库同步 `44110796339` 报
「收盘行情、净值和排名尚未对齐，备库保留上一份完整快照」，`changed=0`
——访客读的 Turso 仍是 11-16，整页依旧空白。

根因：`sync_site_dataset.main()` 的 fail-closed 保护把 quotes 连同未对齐的
equity/preview 一起剔除（都属 RUNTIME_KEYS）。盘中 quotes 是 intraday，
equity/preview 是收盘产物，版本永远对不齐 → 报价永远推不到备库。

改动：
- `sync_site_dataset.py`：抽出纯函数 `keys_to_hold_back()`。收盘版未对齐仍整批
  fail-closed；盘中未对齐时**只扣收益/信号数据、放行 quotes**。前端 v6.15 已把
  「实时报价」与「上一收盘净值」分开标注，不会把错配收益当真。
- `test_replication.py`：新增用例锁定盘中放行报价 + 扣下未对齐收益、收盘仍整批挡。

回归：Python 350 / Node 64 / YAML 25 全绿。

## v6.19 ｜ 2026-11-17 ｜ 盘中停更根治：恢复被 08133d2 抹掉的新鲜度对账与盘中采集

### 盘中整页没数据（用户 22:54 截图全"—"）

根因不是前端、不是数据缺失，是 08133d2（"Publish strategy results once after close"）
把 v6.14 的整套盘中自愈回退成了「只收盘一次」：
- `quotes.yml` 定时从「盘中 30 分钟 + 开盘后关键 + 收盘」砍成单条收盘 cron；
- `reconcile_sessions.evaluate()` 删掉盘中新鲜度分支，只剩收盘判定；
- `dispatch_allowed` 删掉盘中/收盘分桶，采集成功后也不再立即推 Turso。

叠加 egress freeze 档，盘中定时采集全被 skip、对账又判「盘前/休市无需补采」，
于是整个交易日零刷新，页面停在上一收盘日并因前端 settled 快照判定而整页变空。

**诊断铁证**：现网 Turso 数据齐全（equity/preview/quotes 都是 11-16 收盘版）、
Supabase 402 但降级 Turso 正常（vm 复现 level=healthy）、今日 quotes.yml 只有凌晨两次
收盘补采、美东 15:04 盘中 `evaluate()` 却返回 `expected_session=""`。

改动：
- 从 a93a41b 恢复 `reconcile_sessions.py`（盘中按 quotes.ts 年龄判定，>40 分钟补采，
  盘中桶 12 次/收盘桶 6 次）、`test_reconcile_sessions.py`、`quotes.yml`（盘中 cron +
  采集成功立即推 Turso + 门禁留痕）。当前 `trading_window.py`/`live_quotes.py` 的
  `--closing-only` 为可选参数，恢复后的普通 `--task`/`--write` 完全兼容。
- `test_backfill.py` 三段 08133d2 的「只收盘」契约改为「盘中必须实时更新」契约
  （采集后才同步、dispatch 分两种、盘中+收盘多 cron）。
- 前端 v6.15 的盘中呈现修复、v6.17 标签对齐、v6.18 分享图全部保留不动。

回归：Python 349 / Node 64 / YAML 25 全绿。restore 后现网对账判定：
`盘中应有 2026-11-17 快照，线上为 2026-11-16，实时补采`，dispatch_allowed=true。

## v6.18 ｜ 2026-11-17 ｜ 微信转发图标改用方形专用图

v6.16 的 og:image 是 1200×630 横图。微信转发卡片右侧缩略图位是**正方形**，
横图被裁成方块后只剩中间一截曲线、文字全丢，缩到 ~80px 完全看不清（用户截图反馈）。

改动：
- `make_og_image.py` 同时产出两张：`og-card.png`（1200×630 横版，保留给大图预览）
  与新增 `og-icon.png`（600×600 方形专用）。方图主体占满中心：大字标 LEADER QUANT +
  粗上升曲线 + 金色终点 + 「趋势与纪律」标语，96px 缩略仍清晰可辨。
- 5 个页面 og:image / og:image:secure_url 改指向 `og-icon.png`，尺寸标 600×600。
- `test_share_meta.mjs` 更新为锁定方图 600×600 有效、页面无残留旧横图引用（12 项）。

回归：Python 332 / Node 64 / YAML 25 全绿。

## v6.17 ｜ 2026-11-17 ｜ 持仓表与预览卡行业标签对齐

用户截图反馈：「当年策略表现」与「次年策略预览」两卡的行业标签（信息技术/医疗健康等）
样式和位置不齐。两卡本就共用 `.sec-tag`（字体/底色/圆角一致），真因是**布局规则不统一**：
- 持仓表 `.tk-cell` 在 901–1250px 断点竖排且 `.sec-tag{margin-left:0}`；
- 预览卡 `.pv-main` 桌面端清不掉 `.sec-tag` 默认 `margin-left:6px` → 标签右偏 6px，
  且 gap 一边 3px 一边 2px。

改动：
- `site_src/assets/dashboard.css`：新增统一规则 `.tk-cell,.pv-main{display:flex;
  flex-direction:column;align-items:flex-start;gap:2px}` 与 `.tk-cell .sec-tag,
  .pv-main .sec-tag{margin-left:0;margin-top:0}`；删掉 901–1250px 断点的冲突覆盖；
  两卡 ticker 字距统一为 `-.4px`。移动端规则去掉冗余的 sec-tag 覆盖。
- 新增 `test_label_alignment.mjs`（4 项）：锁定两卡共用竖排规则、标签无缩进、
  ticker 排版一致、无残留断点覆盖。

回归：Python 332 / Node 63 / YAML 25 全绿。

## v6.16 ｜ 2026-11-17 ｜ 微信转发分享卡片（og:image）

### 微信转发只有纯文字空白卡片

根因：所有页面 `<head>` 只有 `<title>` + favicon，**没有任何 Open Graph / meta description
标签**，微信抓取不到标题、描述和缩略图，只能退化为纯文字。

改动：
- 新增 `site_src/assets/og-card.png`：1200×630、67KB 的高级分享图。深墨绿渐变 + 金色顶线 +
  青绿上升净值曲线 + 品牌字标 +「趋势与纪律」主标语；不写实时数字，转发链接长期有效。
  生成器 `make_og_image.py`（Pillow，可重复运行）。
- 5 个页面（index/portfolio/strategy/signals/report）全部补齐 `og:type / og:site_name /
  og:title / og:description / og:image（绝对 HTTPS URL）/ og:image:type/width/height/alt /
  og:url` 以及 `twitter:card=summary_large_image`。跳转空壳页也带 og，`og:url` 统一指向首页，
  转发任意页面都显示同一张主卡片。
- 新增 `test_share_meta.mjs`（11 项）：锁定每页 og 标签齐全、图片绝对 HTTPS、PNG 尺寸 1200×630
  且体积合规，防止站点重构再次丢失分享卡片。

回归：Python 332 / Node 59 / YAML 25 全绿。

## v6.15 ｜ 2026-11-17 ｜ 盘中呈现修复 + 历年表格持仓列前移

### 盘中「没数据」真相：显示层把正常数据藏了，不是数据缺

用户反馈盘前/盘中页面数据异常、没数据，并提议「盘前盘中干脆不更新、只盘后更新」。
现网实测证伪：盘前首页 SPY 739.95、收益 +69.28%、今日表现 -6.74% 全部正常；
盘中 `quotes/equity/preview` 三者数据也齐。根因在 `site_src/assets/page.js`
第 363 行：`Q = q && q.intraday !== true ? q : null` —— 盘中把 `Q` 置空，
而顶部 SPY ticker（`renderTick`）和仓位建议（`DSH.marketAdvice`，本身已原生
支持盘中快照）都只读 `Q`，于是盘中显示「SPY —」「建议待更新」，被误读成没数据。

**没有采纳「停盘中更新」**：那会砍掉盘中实时价，且与 v6.14 刚修好的
「心跳 → 新鲜度对账 → critical 补采」采集契约直接冲突。修呈现层，不动采集。

改动：
- `page.js`：`Q = q || null`，盘中保留最新快照供 ticker/建议展示；收益归属仍由
  `DSH.lastVerifiedDay`（只看 equity、带收盘日期标注）与 `today()`/`yearResult()`
  的 session 校验独立把关，与展示用途解耦，fail-closed 不变。
- `page.js`：ticker 时间标注按 `Q.intraday` 区分「盘中/收盘」，盘中不再谎称收盘。
- `test_online_quotes.mjs`：新增契约测试，锁定「盘中不得清空 Q」「ticker 区分盘中」
  「新鲜盘中快照能算出仓位建议」。

### 历年效果表：持仓列从第 4 列移到第 2 列

截图显示线上 `策略历年效果` 表头为 `年度/收益率/最大回撤/持仓`（持仓在最后），
按用户要求改为 `年度/持仓/收益率/最大回撤`。同步改三处：
- `site_src/index.html`：`<thead>` 表头顺序。
- `site_src/assets/page.js`：`<tr>` 行渲染的 `<td>` 顺序。
- `site_src/assets/dashboard.css`：`.yr` 列宽定位（`nth-child(2)` 宽列 + `nth-child(3/4)` 窄列，
  桌面端与移动端断点均同步），避免持仓列变窄、收益列被撑宽。

回归：Python 332 / Node 48 / YAML 25 全绿。

## v6.14 ｜ 2026-11-12 ｜ 自动更新彻底翻案：从「场次齐不齐」改为「报价新不新」

### 现象（用户第 N 次反馈「还是不能自动更新」）

UTC 11-11 20:36 实测现网 Turso：`quotes.session=2026-11-11`、
`intraday=True`、`ts=2026-11-11T15:21:00Z`（美东 10:21），
即访客已经 **5 小时 15 分钟**没看到新报价；`equity/preview` 停在
11-10 收盘版。与此同时 `场次对账 · pg-cron` 每 20 分钟全绿、
`网页发布` success、`看门狗` 无告警——**全链监控看不见停更**。

### 三层串联真因（全部有线上实证，不是推测）

1. **额度冻结把定时采集整批跳过**：本计费周期（10-28~11-28）
   `egress_budget.py --workflow 行情快照 --fast` 返回
   `{"allow": false, "mode": "freeze", "estimated_mb": 17228, "budget_mb": 3000}`。
   freeze 档只放行 `--critical`；而盘中 `*/30` schedule 不带
   `--critical`（只有 opening / closing 带），于是 11-11 全天盘中
   采集 100% 被跳过。运行 `43091849935` 的作业摘要显示
   「刷新在线行情 = **skipped**」，但整个 run 仍是 **success**。
2. **对账只问「当日有没有快照」**：`evaluate()` 盘中分支注释写着
   「盘中一次有效快照即可，不强求 30 分钟级」，只要
   `current == session` 就返回「盘中快照已在线」。心跳再勤也永远不会
   派发补采，这是把「状态驱动」做成了半截。
3. **被跳过的采集伪装成成功**：`workflow_run` 看到 quotes success
   就以为链路健康；`reconcile.yml` 对 quotes 成功还会延后到
   「备库同步完成」再对账，而 skipped 的采集根本没派发同步 →
   这条触发源也消失。

叠加结果是：15:20 那次 `workflow_dispatch`（带
`TRADE_FORCE_BUDGET=1`，唯一能穿 freeze 的通道）留下 15:21 的报价后，
系统就再没有任何力量推动数据前进。

### 修复：一条明确的新鲜度契约

- `reconcile_sessions.evaluate()` 盘中改为按**访客实际读到的
  `quotes.ts` 年龄**判定：`now - ts > MAX_QUOTE_AGE_MIN(40)` 即
  `need_action=True / mode=intraday`，理由打印具体分钟数。
  「当日有快照」不再是充分条件；未来时间戳不触发自激。
  收盘版 / 盘前 / 周末 / 迟到补采逻辑一律不动。
- 盘中补采上限 `3 → 12`、冷却仍 30 分钟：freeze 档会一直持续到
  11-28 新周期，整个交易日可能全靠对账补采刷新（6.5 小时约 13 次），
  旧上限 3 次会在上午用光、下午重新停更（11-10 收盘被挡的同型缺陷）。
  12 次 × 约 2MB 相对 17GB 周期用量可忽略；收盘桶仍是独立 6 次。
- `quotes.yml` 新增「门禁拒绝时显式留痕」步骤，把
  `gate.allow` / `egress.allow` / `mode` 钉进运行日志，并声明
  「success 不代表报价已刷新」，杜绝假健康。
- **不绕过 freeze**：正确解法不是给每 30 分钟采集开 `--critical`
  白名单（那会废掉额度保护、重演超额），而是让 freeze 档下的刷新
  正式由「平台外 pg_cron 心跳 → 新鲜度对账 → `critical=true` 补采 →
  立即同步 Turso」承担。补采的 `workflow_dispatch` 本来就有
  `TRADE_FORCE_BUDGET=1`，闭环不受额度档位影响。

### 线上实证（修复后、现网真实数据）

```
python reconcile_sessions.py --no-history
{"need_action": true, "mode": "intraday",
 "reason": "盘中 2026-11-11 报价已 323 分钟未刷新（上限 40），实时补采",
 "source": "turso-http", "dispatch_allowed": true}
```

同一份数据、旧代码会输出「盘中 2026-11-11 快照已在线」而零动作。

### 回归

Python **352** / Node **43** / YAML **25** / 自检
`21 + 9 + 32 + 15` / `bash -n` 全绿；新增 5 项对账单测
（陈旧触发、40 分钟边界、未来时间戳、整日配额、契约防删）。

### 边界（如实）

- freeze 档到 **11-28** 才随新计费周期重置；期间盘中刷新间隔约
  30~60 分钟（心跳 20 分钟一拍 + 40 分钟阈值），不是 30 分钟准点。
  新周期后 `*/30` schedule 恢复，补采自动退化为纯兜底。
- GitHub Actions 整体故障期间 pg_cron 的 `workflow_dispatch`
  同样失败；恢复后 ≤20 分钟必有下一拍，这是免费额度下的上限。
  本次 20:20 的运行即出现 `startup_failure`（排队 14 分钟）。
- `preview` 的 12 只除息标的仍等东财日线重算前复权历史，
  保持 fail-closed，勿为「CI 变绿」绕过 `historical_lineage`。

---

## v6.13 ｜ 2026-11-11 ｜ 11-09 停更真因翻案：跨场次除息审计 + 收盘结算复核

**先纠正 v6.12 的错误结论**：上一版把 AMP/GWW/IBM/VMC 的
`Incremental source adjustment factor discontinuity` 归为「11-09 历史价格
缺口、属于 historical_lineage 回填链路」。用源站原始日线实证后确认
**完全不是历史缺数据**，也不需要任何外部数据源补历史价。

### 实证（`push2his` `106.*` `klt=101` `fqt=0/1`，11-06 ~ 11-10）

| 标的 | 11-06 raw / adj | 现金差额 | 归零日（除息日） |
|---|---|---|---|
| AMP | 501.49 / 499.79 | $1.70 | 2026-11-09 |
| GWW | 1440.70 / 1438.21 | $2.49 | 2026-11-09 |
| VMC | 282.72 / 282.20 | $0.52 | 2026-11-09 |
| IBM | 245.00 / 243.31 | $1.69 | 2026-11-10 |

前复权序列在除息日之前是「减去一笔固定现金分红」，除息日起
`raw == adj`。IBM 的 `adj/raw` 比值在 11-06 与 11-09 相差 `3.2e-5`
（源价格只有 2 位小数造成的舍入），被旧代码的 `1e-6` 阈值算成第二次
跳变，于是报 `unstable factor shape: ['2026-11-09', '2026-11-10']`。

### 真正根因：审计假设与拼接能力自相矛盾

`prepare_live_ranking.prepare()` 明确允许跨场次增量拼接
（`begin=old['source_end']`），但 `factor_rebase_evidence()` 却硬编码
要求「唯一因子跳变必须落在当前 session」。11-09 的采集被 GitHub
schedule 跳过、上下文封存在 11-06，11-10 才拼接，于是 11-09 的合法
除息被永久判成源损坏——连续 6 次运行同一错误。

### 本版修复（`c5397bd`）

- 跳变判定改用 `raw − adjusted` 的**绝对现金差额**（单次分红是精确常数），
  消除 2 位小数比值噪声；容差 `0.02` 与源精度一致。
- 除息日改为「窗口 `(anchor, session]` 内唯一、且属于已复核 NYSE 交易
  日历」。`prepare()` 复用既有连接读 `v_market_calendar` 并与 quotes
  快照的 `calendar_sha256` 绑定，**不新增出口流量**。
- 新增三项比原来更严的自洽校验：跳变前差额必须恒为正、跳变后必须
  恒为 0、除息日晚于当前场次必须拒绝。
- 行情快照独立佐证分两路：除息日=当前场次仍要求 `pc` 为除息调整后
  前收（`adj != raw`）；除息日在更早场次则要求 `pc` 与封存前一场次的
  `raw/adj` 精确对账。5% 缩放上限、缺失 quote 拒绝、no-rebase 短路
  全部保留，**没有放宽任何一条既有门禁**。
- `evidence` 增 `ex_date` / `cash_amount` 便于审计。
- 新增 `test_cross_session_dividend.py` 15 项（含四只实测日线 fixture、
  多次跳变 / 非交易日 / 负分红 / 未归零 / 越窗 / pc 不符 / 超 5% 仍拒绝），
  纳入 `ui-publish.yml` 与 `live-strategy.yml` 回归命令及 push paths。

### 收盘结算复核（本版第二个改动）

线上又发现：今天 `21:17` 与 `21:50` 两条收盘 cron **都被 GitHub 丢弃**
（全天只有 20:08 / 20:45 / 21:08 三次 schedule），而状态对账只问
`quotes.session` 齐不齐、看不见「快照内容是否已结算」。手动在 21:57
重采一次收盘快照后，AAPL / NVDA / AKAM 立刻从
`Closing bar not settled` 转为通过。
`reconcile.yml` 因此新增「收盘结算复核」步骤：目标场次=今天、UTC
`21:30~23:59`、当日尚无其他 `backfill-closing` 运行时，派发**每日最多
一次**关键补采；只调用既有工作流，不改数据门禁、不唤醒 Neon。
`test_reconcile_outputs` 增 2 项结构回归，`bash -n` 校验通过。

### 线上验证

- `42909502402`：修复后 `stored: 4`、`already_online` 486 → **490**，
  四只复权异常全部消失。
- `42909950429` → `42910107173`：重采后 `requested` 19 → 15 → **12**，
  `already_online` **493**；三个 `Closing bar` 类全部通过。
- 回归：Python **347** / Node **43** / YAML **25** /
  自检 `18+9+32+15` 全绿。

### 仍未完成，如实说明：`preview` 还差 12 只

剩余 12 只（PCAR / BKR / F / AEP / ETN / PPG / ROL / TGT / URI /
WELL / V / WST）报 `Previous close not settled`。双源实测：新浪与东财
**实时**接口给出的昨收完全一致（PCAR 105.38、F 12.37、TGT 164.74），
而东财**日线** `fqt=0/1` 的 11-09 收盘仍是未调整价（105.73 / 12.52 /
165.90），差额恰好是一笔股息。即这 12 只在 11-10 除息，报价源已按
除息调整昨收，**日线源的前复权历史尚未重算**（IBM 已重算，故能通过）。

这是外部数据源的分批更新延迟，不是本仓库缺陷。放行会让
`normalized` 序列少计一次股息、污染策略口径，因此**没有绕过门禁
或构造价格**。`reconcile_outputs` 每 20 分钟心跳 / 30 分钟冷却持续
自动重算，源一旦重算即自动补齐，无需人工干预。
`equity` 已刷新到 `2026-11-11 05:00`；`signal` 是年度锚点，一年一更。

## v6.12 ｜ 2026-11-11 ｜ 修复「页面没刷新」：配额分桶、计算后同步、输出对账自愈

**现象**：用户反馈数据没刷新。北京时间 11-11 05:23（UTC 11-10 21:23）实测，
现网 `quotes` 只有 `20:46` 的**盘中版**（`intraday=True`），页面
「净值截至(北京)」停在 `2026-11-07 05:00`（UTC 11-06 21:00），
`equity` / `preview` / `signal` 分别停在 11-06 / 11-06 / 11-05。

**四处串联根因（均为线上实证，不是推测）**

1. **共用配额吃光收盘补采**：`reconcile_sessions.dispatch_allowed` 把同一场次
   所有 `workflow_dispatch` 补采一起计数。11-10 的 `01:58 / 09:37 / 13:23 /
   14:32 / 15:44` 五次盘中/手工补采超过「每场次 3 次」上限，于是 21:20 的
   对账虽然正确判定 `need_action=true, mode=closing`，却被
   `dispatch_allowed=false「场次 2026-11-10 已补采 5 次，达上限」` 永久拒发。
   收盘版是每日必须产出的一次，不该和盘中临时补采抢配额。
2. **场次幂等账本一直写不进去**：`run_guard.mark_done` 插入
   `sys_event(kind='compute')`，违反生产上的 `sys_event_kind_check`，日志
   `WARN 账本写入失败`，`should_skip` 永远查不到记录，每轮重复计算白耗 egress。
3. **同步顺序反了**：`db-sync.yml` 只由 `quotes.yml` 采集成功派发，而净值 /
   排名是在 `workflow_run` 之后才计算的。同步跑在计算前面，算完的
   `equity` / `preview` 要等下一次定时同步才进 Turso。
4. **输出链失败后没有任何重试**：21:27 的 `42905163113` 里 `equity` success、
   `ranking` failure，报 19 只标的 `Closing bar not settled` /
   `Previous close not settled` / `adjustment factor discontinuity` →
   `Incomplete current universe context`。quotes 对账只看行情，
   完全看不见「净值/预览落后」，唯一补救是下一次 push 或人工派发，
   这就是连续 4 天停更的直接原因。

**本版五处修复**

- `quotes.yml` 增加 `run-name`，把补采类型写进运行标题
  （`backfill-closing` / `backfill-intraday`）；`reconcile_sessions.py`
  按类型**分桶计数**：盘中上限 3 / 冷却 30 分钟，收盘独立上限 6 /
  冷却 10 分钟（短于 20 分钟心跳一拍）；加 run-name 之前的老运行归盘中桶。
- `run_guard.py` 账本 kind 改用生产已验证合法的 `validation`（查询只按
  source/subject/status/metrics，去重语义不变）。
- `live-strategy.yml` 新增 `sync_outputs` job，`needs: [equity, ranking]`，
  任一计算成功即派发 `db-sync.yml -f targets=turso`；ranking 失败也不拖住
  已成功的 equity。权限从 `actions: read` 升到 `write`。
- 新增 `reconcile_outputs.py`：只读 Turso 比较 `quotes.session`（须为收盘版）
  与 `preview.session`，落后即派发 `live-strategy.yml` 重算；冷却 30 分钟、
  当日 6 次上限、在途阻断、网络异常 fail-open。由心跳 / workflow_run /
  错峰 cron 任一对账运行唤起，数据源 settle 后下一拍自动补回。
- `reconcile.yml` 接入输出对账与自检；本轮已派发行情补采时跳过输出检查，
  避免两处同时写主库。

**线上实证**：手动派发收盘逻辑时间补采 `42904997163`（`as_of=21:17`）→
`刷新在线行情` success → `42905141858` 同步 success → 现网 `quotes` 变为
`ts=2026-11-10T21:00:00Z, session=2026-11-10, intraday=False`。
本地用真实 Turso 跑两个对账器：`reconcile_sessions` 判「收盘 2026-11-10
快照已在线」零动作；`reconcile_outputs` 判「预览场次 2026-11-06 落后于
收盘场次 2026-11-10，需重算」。

**推送后线上闭环**（`42906288792` / `42906288272` / `42906502893`）：
场次对账判「收盘快照已在线」零动作；输出对账判预览落后并自动派发
`live-strategy.yml`；`sync_outputs` job success 并派发 `db-sync.yml`；
现网 `equity` 变为 `updated=2026-11-11 05:00`、`last_session=20261110`，
页面「净值截至(北京)」由 `2026-11-07 05:00` 刷新到 `2026-11-11 05:00`。
`ranking` 仍因外部数据源未结算失败（505 只中 486 只已落地、剩 19 只），
自动重算由心跳每拍持续尝试，无需人工介入。

**边界**：19 只标的的收盘 bar / 前收价结算来自外部数据源，本版不伪造、
不绕过 `live_ranking` 的 fail-closed 校验；自动重试会持续到数据源给出
可核验的收盘价为止。11-09 历史缺口导致的 `adjustment factor discontinuity`
仍属历史回填链路，未绕过 `historical_lineage` 第二道门禁。

## v6.11 ｜ 2026-11-10 ｜ 平台外心跳已接入：兜住 GitHub 整体故障

用户授权「全面操作实现」后，把第 4 层冗余从「预留接口」变成**线上实际运行**
的独立时钟。提交：`f6ad964`、`c3a369c`；安装运行：`42850731333`（jobid `7`）。

**线上探查实证**（`heartbeat-setup.yml` → `inspect`，`42850361187`）：
`pg_cron` / `pg_net` / `supabase_vault` 三个扩展均可用；Vault 的
`gh_dispatch_token` 仍有效；`repository_dispatch` 实测 **403**（该
fine-grained PAT 只有 `actions:write`，缺 `contents:write`），
`workflow_dispatch` 实测 **204**。安装器据此自动降级为
`workflow_dispatch + inputs.source=pg-cron`，无需人工判断。

**落地内容**
- 新增 `external_heartbeat.py`：`inspect / enable / disable / verify / health /
  self-test`。`enable` 幂等装 `cron.job` = `trade-reconcile-tick`，
  `*/20 * * * *`，用 `net.http_post` 打 GitHub API 唤醒场次对账。
- 新增 `heartbeat-setup.yml` 作为**唯一安装入口**，只能手动
  `workflow_dispatch`，不随 cron 自动改线上调度；CI 临时口令用完即删。
- **额度安全**：只唤起只读对账，绝不派发采集；间隔硬限 `5..60` 分钟，
  默认 20；不恢复 `trade-dispatch` / `trade-dispatch-market` 两个高频作业。
  单次出站约 300 字节、72 次/天，与 11-06 事故的高频整链派发不同量级。
- **凭据安全**：`cron.job.command` 里只写 `vault.decrypted_secrets` 子查询
  引用，明文 PAT 不进仓库 / 日志 / 运行输出；`verify` 回传布尔结论而不回传
  command 内容。
- `reconcile.yml` 增加 `run-name` 来源标记（心跳运行标题
  `场次对账 · pg-cron`）、`workflow_dispatch.source` 输入、每次对账的
  `external_heartbeat.py --health` 存活检查（>90 分钟未到达只 warning，
  不阻断）。`is_tick_run` 按标题识别，手动派发不再被误算成心跳。
- `verify` 增查 `cron.job_run_details` 与 `net._http_response`，便于确认
  每一拍真的发出并收到 2xx。

**线上验收（全链实证，非推测）**
- 安装 `42851393635`：jobid `8`、`*/20 * * * *`、mode `workflow_dispatch`，
  即时拍点 `net.http_post` 返回 request id `885`。
- 即时回执 `verify 42851482104`：`net._http_response` **204**，
  GitHub 运行 `42851433101`「场次对账 · pg-cron」success。
- **自动拍点** `16:20 UTC`：`cron.job_run_details` `16:20:00.257 succeeded`
  → `net._http_response` `16:20:00.356` 返回 **204** → GitHub `42853461788`
  success；该次对账判定 `need_action=false`「盘中 2026-11-10 快照已在线」，
  **零派发补采**，证明心跳不会制造冗余采集。
- `verify 42853618466`：`command_contains_plaintext_token=false`、
  `command_references_vault=true`；CI 内 `--health` 输出
  `{"healthy": true, "age_min": 0}`。

**边界**：GitHub 整体故障期间 pg_cron 的请求同样失败；价值在于 GitHub
恢复后 ≤20 分钟必有下一拍到达，不依赖 GitHub 调度器自愈，随后状态驱动
对账补齐 20 小时窗口内缺失场次。它不能「GitHub 宕机时继续产数据」。
失效路径（Supabase 暂停 / token 2027-01-26 到期 / pg_net 停用）下前 3 层
触发源仍工作，并由 `--health` 留 warning。操作手册与轮换步骤见
`docs/EXTERNAL_CRON.md`。

**回归**：Python 305 / Node 43 / YAML 25 / 自检 `30+15+13` 全绿。

---

## v6.10 ｜ 2026-11-10 ｜ 破除「cron 单点」：状态驱动场次对账 + 多触发源容错

**背景 / 根因复盘**（用 `gh run list` 实证，不是推测）：用户反复看到「流水线不自动执行」。
近 60 次运行中 `schedule` 只占极少数，且：

- 11-10 盘中 `13:00~15:13 UTC` 期间 `行情快照` **一次 schedule 都没触发**；
- 11-10 仅有的两次 schedule 落在 `03:35` / `03:49 UTC`，是前一日 `21:17`/`21:50`
  收盘任务**延迟约 6 小时**到达；`备库同步` 的 `21:55` 被拖到次日 `03:26`；
- `看门狗` 自身也是 `schedule: 5 * * * *`，11-10 只有 `09:37` 一次记录 ——
  **自愈的唯一入口和被自愈的对象依赖同一个不可靠触发器，属共模故障**；
- 下游 `live-strategy.yml` / `e2e.yml` 用 `workflow_run` 且只在
  `conclusion == 'success'` 时运行，上游一失败就整片 `skipped`；
- `publish_ui.py` 抓 Pages 基线遇 `HTTP 503` 直接抛错 → `build` 失败 →
  `deploy` 沿 `needs` 跳过（11-10 最后两次发布都栽在这里）。

结论：GitHub Actions 免费版 scheduled events 是**尽力而为**，延迟 / 丢弃无法通过
仓库内配置消除。此前所有补丁都在「让某条 cron 更宽容」，没有解决单点依赖。

**更早的转折点**：`docs/EXTERNAL_CRON.md` 记录项目曾配置 Supabase
`pg_cron → GitHub API` 作为平台外准点时钟，但 `sql/124_egress_schedule.sql`
在 **11-06** 为收敛 egress（1139 次 / 10 天、19.928 / 5 GB）把
`trade-dispatch` / `trade-dispatch-market` **一并停掉**，调度权 100% 收归
GitHub Actions。运行记录完全吻合：11-06 还有每 5 分钟规律的 dispatch，
11-07 降为每 2 小时，11-08 起只剩零星手动派发。省流量是对的，但把唯一
独立时钟也关掉，才让「GitHub 一延迟就全哑」变成必然而非偶发。
本版不恢复那两个高频采集作业（那是超额放大器），而是把 `repository_dispatch`
接口留好，供低频「只唤起对账、不触发采集」的外部心跳使用，详见该文档。
（**v6.11 已把该心跳实际接入并上线**，以下为当时状态的历史记录。）

**本版六处修复**

1. **状态驱动取代时间驱动**：新增 `reconcile_sessions.py`。只读浏览器同源的
   Turso 公开端点，用已复核 NYSE 日历算出「当前应有的场次」，只问「线上有没有」，
   不问「现在几点 / cron 该不该跑」。盘中缺当日快照 → 实时补采；收盘后缺收盘版
   或 cron 迟到数小时 → 按逻辑时间 `as_of=close+17min` 补采；盘前 / 周末 / 休市
   检查最近已收盘场次。20 小时补采窗口与 `live_quotes.logical_time` 同口径。
   只读、纯标准库、网络异常一律 fail-open，不阻断任何主流程。
2. **多触发源破除共模故障**：新增 `reconcile.yml`，以 ① `workflow_run`（四个上游
   跑完就对账，成功失败都触发）② 独立错峰 cron（`:17,:47` 每小时 + `22:25` 收盘兜底）
   ③ 手动 / push 三重方式唤起。行情快照**成功**时不立即对账（同步还在途会误判），
   延后到「备库同步完成」事件；**失败**则立即对账补采。三重防自激：数据已齐不派发、
   30 分钟冷却 + 在途检查、同一场次最多补采 3 次。与 `selfheal` 共用运行历史作
   分布式去重，两者不会重复派发。
3. **采集 → 同步变成严格顺序链**：`quotes.yml` 原先只有 `closing` / `opening` /
   `workflow_dispatch` 采完才推 Turso，盘中 30 分钟那次要等 `db-sync.yml` 的
   **另一条独立 cron** —— 两条都可能被丢弃，于是「主库已更新、页面读的 Turso 仍旧」。
   现在**每一次采集成功都立即派发同步**；只有定时收盘才带 `turso,neon`。
   `db-sync.yml` 的 `cancel-in-progress` 改为 `false`，防止刚采到的数据那次同步
   被后续定时同步取消。定时同步降级为纯兜底。
4. **发布链路不再被 Pages 抖动卡死**：`publish_ui.py` 的基线读取与 `gh` 调用加
   退避重试；静态金融数据早已迁到在线库，Pages 基线 `404` / 持续 `5xx` 时降级为
   warning 并跳过逐字节比对（真正读到且不一致仍 fail-closed）。新增
   `test_publish_ui.py` 8 项回归。
5. **修掉「每轮采集后必然短暂误报」**：`fresh_until` 是行情源 20 分钟时效口径，
   而生产采集是盘中 30 分钟一次，直接用它判横幅会在 `14:53~15:03` 这类窗口
   必然弹出「行情更新超时」。新增展示层专用 `DSH.quoteStaleForDisplay()`，
   盘中快照给 45 分钟宽限（30 分钟节奏 + 15 分钟排队容错），收盘版仍按
   `fresh_until` 严格判定。`DSH.quoteFreshness` 业务口径一字未改，净值依赖 /
   `todayUnavailable` 等判断不受影响。

6. **盘中「本应秒退」却天天变红**：`live_strategy.run_equity()` /
   `live_ranking.run()` 原先第一行就是严格的 `load_snapshot()`，报价核验
   （`watchdog_checks.quote_problems`）在 `run_guard.should_skip()` **之前**执行。
   生产采集是 30 分钟一次，而心跳阈值是 15 分钟，于是「报价刷新任务超过
   15 分钟未成功」必然命中，作业还没走到「盘中快照不重算净值」就抛错，
   `在线净值与动态排名` 每次盘中触发都是红色 failure。现在先用
   `load_snapshot(strict=False)` 轻量取 payload 让 run-guard 秒退，
   **真要写净值（收盘场次）时再严格复核报价时效**，fail-closed 门禁一字未松。
   新增 `test_intraday_skip.py` 4 项锁定调用顺序与「收盘仍严格」两条边界。

**关于 `freeze` 档（不是故障，是刻意保护）**：本周期 `estimated_mb≈20417`
/ `budget_mb=3000`，`egress_budget` 判 `freeze`，盘中非关键刷新一律跳过
（`allow=false`），跑出来是 `skipped` 而非 `failure`。关键任务带
`--critical` 仍放行，`workflow_dispatch` 补采有 `TRADE_FORCE_BUDGET=1`
强制放行 —— 所以收盘 / 开盘 / 自愈补采三条链路不会因超额而断。
这是「已超额就不再做无意义的盘中重复刷新」的额度策略，不是流水线停摆。

**回归**：Python `296` 项全绿（新增 `test_reconcile_sessions` 20 项、
`test_publish_ui` 8 项、`test_intraday_skip` 4 项）、Node `43` 项全绿、
工作流 YAML `24` 份解析通过、`trading_window` 自检 `15` 项 +
`reconcile_sessions` 自检 `13` 项全 OK。

**边界（不夸大）**：GitHub cron 仍不保证字面准点，本版也不承诺「某分某秒必跑」。
可靠性来自「任意一次运行都对账 → 缺什么补什么 → 幂等去重 → 失败自动重试」，
即使一整天的 schedule 全被丢弃，只要有一次运行到达（或独立兜底 cron 到达），
缺口就会被补齐。另：`collect-full.yml` / `collect-ci.yml` / `backfill-prices.yml`
是**历史数据回填**链路，分别因 Yahoo 补缺未完成、`HTTP 402` 付费墙、
Alpha Vantage 免费 25 次/日限流而周期性失败，与日更链路无关，不绕过往返门禁、
不伪造历史价格（如需消除这些红色失败可另行降频或改手动）。

## v6.9 ｜ 2026-11-10 ｜ 手动派发脏数据防护、自愈分时补跑、开盘即同步

**背景**：v6.8 修掉了「GitHub 延迟 / freeze 拦截 / 同步早于采集 / job 超时」四个断点后，
11/09 的收盘数据仍无法补回（在线挂牌只保留最近一个场次，盘前 `gb_spy` 会把前收价
写成现价、涨跌额置 0）。页面因此仍显示「截至 11/06」+「行情更新超时」。本版把
**「开盘后 30 分钟」与「每日收盘」两次关键采集**剩下的三个结构性漏洞补齐。

**本版六处修复**

1. **手动派发不再无条件绕过日历门禁**。`quotes.yml` 的 `workflow_dispatch` 分两种：
   带 `as_of` 是看门狗自愈的延迟补跑（逻辑时间由 `live_quotes.logical_time` 用
   20h 上限 / NYSE 日历场次 / 收盘后窗口三重校验），按 `closing --late-ok` 放行；
   **不带 `as_of` 的人工实时验证改借 `intraday` 日历窗口裁决**（`GATE_EVENT=schedule`）。
   实测盘前新浪三字段自洽但语义是假的（`p=pc=752.69`、`chg=0`），原先放行会把整轮
   假报价写进生产并污染净值。非交易时段强制验证仍可用 `TRADE_FORCE_COLLECT=1`。
2. **自愈按所处时段选补跑方式**。`selfheal.dispatch_args()` 原先无条件带
   `as_of=上一交易日收盘后 17 分钟`：盘中派发时逻辑时间被固定到昨日，而在线报价
   已是今日时间戳，`source_time` 判 `Future source quote`，必然失败，形成
   「告警 → 派发 → 再告警」的无效循环。改为：盘中抓实时价不带 `as_of`；
   收盘后 / 次日凌晨用 `closing_as_of()` 补最近一次收盘（20h 内）；
   当日盘前不派发，交给开盘关键 cron。所有行情补跑仍带 `critical=true`。
3. **开盘采集成功后立即推 Turso**。原先「采集成功即同步」只对 `closing` 生效，
   开盘那次只在主库落地，访客（读 Turso）要等下一次 30 分钟定时同步才看到。
   现在 `opening` 成功后立即派发 `db-sync.yml -f targets=turso`，
   `closing` 才派发 `turso,neon`（Neon 每工作日只唤醒一次的额度约束不变）。
4. **自愈 / 人工补采成功后也必须立即同步**。第 3 点初版只放行 `opening`/`closing`
   两种 schedule 任务；看门狗派发的 `workflow_dispatch` 走 `intraday` 任务，
   会出现「主库快照已更新、Turso 仍旧、页面继续告警、自愈反复重采」的断链。
   现在同步条件加上 `github.event_name == 'workflow_dispatch'`，且只有
   **定时收盘**（`TASK=closing && EVENT=schedule`）才推 `turso,neon`，
   盘中补采只推 Turso，绝不误唤醒 Neon。
5. **看门狗不再把盘中「净值版本落后」判为故障**。`watchdog_site_check` 调用
   `published_dependency_problems()` 时，盘中快照的 `equity`/`preview` 因
   `run-guard` 明确「净值/预览只在收盘场次计算」必然落后于刚写入的盘中报价，
   于是 A/B 两组共 4 条 problem → 每小时告警 + 开 Issue + 派发必定被 SKIP 的
   `live-strategy.yml` 空转。现在 `quotes.intraday=True` 时把这两类「版本落后」
   降级（其它依赖错误仍告警），收盘场次 `intraday=False` 照常严格校验——
   那时净值没跟上就是真故障。新增盘中/收盘正反两组回归。
6. **看门狗增加「盘中当日快照缺失」早发现**。实测 GitHub 免费账户的
   scheduled 事件会整批延迟甚至整点不触发：2026-11-10 15:00 UTC 的
   `opening` cron 与 `*/30 13-20` 盘中 cron 到 15:04 都没有产生任何 run。
   原先只看「收盘后 90 分钟」与 72 小时阈值，会让开盘到收盘这大半天失明。
   现在交易时段内（开盘后 35 分钟宽限 ~ 收盘）若 `quotes.session` 不是当日，
   立即报「行情停更：… 盘中快照缺失」，`selfheal` 派发 `quotes.yml` 盘中实时
   补采，补采成功后立即同步 Turso——**闭环不再依赖 cron 是否准时**。
   新增 3 项回归（缺失早发现 / 当日已到位不误报 / 开盘宽限不误报）。

**平台级限制（如实记录）**：GitHub Actions 免费层的 scheduled 事件延迟/整批
投递无法在本仓库内消除。因此「按字面时刻 100% 准时」不能由 cron 单独保证；
本版的可靠性来自「多关键时刻 + 延迟补跑 `as_of` + 盘中早发现 + 自愈补采 +
看门狗 + 采集成功即同步」的多层冗余，保证的是**数据不丢、页面不中断**。
若要求严格准点，需引入外部触发源（第三方 cron → `repository_dispatch`），
这需要另行授权与凭据，本版没有擅自接入。

**线上实证（2026-11-10 14:32~14:35 UTC，真实交易时段）**

- 盘前 14:19 UTC：`gb_spy` 为 `p=pc=752.69`、`chg=0`（09:10AM EST），
  盘前 push 触发的行情工作流被新门禁判 `before_window`，采集步骤全部 skipped。
- 开盘后 14:32 UTC：`p=747.48`、`pc=752.69`、`chg=-0.69`（09:32AM EST），
  数据源恢复正常；752.69 即 11/09 收盘价。
- 派发实时采集 run `42835142288`：`{"write":true,"changed":true,"count":510,
  "session":"2026-11-10","source_as_of":"2026-11-10T14:33:00Z"}`，
  510 只标的全通过校验，第一次尝试失败由自动重试救回。
- 同步 run `42835405683`：`{"ok":true,"read_source":"supabase","degraded":false,
  "changed":1,"keys":["quotes"],"event_written":true}`；Turso `quotes` 从
  11/06 前进到 11/10 14:33 UTC。
- 无头 Chrome 真实渲染线上首页：「行情更新超时」「建议待更新」「大盘验证不可用」
  「主数据库暂不可用」「备用数据库」全部归零，`#serviceBanner` 为空。
- `在线净值与动态排名` 由采集成功自动触发并 success（run `42835325033`）。
- 最终网页发布 run `42836749622` 三 job 全绿；E2E run `42836760056` 全绿；
  看门狗 run `42836486928` 得 `PROBLEMS=0`、开 Issue **skipped**、
  `actions_dispatched=0`、三库一致性 `PROBLEMS=0`。
- `每日全量更新` 复验 run `42837509245`：旧报价导致的「更新在线 A/B 动态排名」
  失败已消失，日志出现 `IDENTITY_RESOLUTION_APPLIED`（12 只显式排除、价格序列未解锁）；
  仍停在第二道**有意保留**的 fail-closed 门禁
  `historical_lineage.require_complete_history(): IR,JCI`。这是既有的历史证券身份
  完整性人工决策事项，与本次行情停更无关，**本版没有绕过**。

**根因澄清**：`每日全量更新` / `在线净值与动态排名` / `线上 E2E` 的失败是同一个源头的
连锁反应——线上报价快照停在 11/06，`watchdog_checks.quote_problems()` 的
「报价未达到交易所应有时点」把整条链 fail-closed。这是**正确**的数据保护，
不需要放宽；11/10 快照一旦落地，下游自动恢复。

**已知限制（不掩盖）**：11/09 的收盘快照无法从在线挂牌补回，这是数据源只保留最近
场次的物理限制，不是代码缺陷；净值曲线中 11/09 这个点需由已封存日线事实另行
重建，本版没有伪造或回填任何历史价格。另外收益卡片的「截至 11/06」来自
`equity` / `preview`，`run-guard` 明确输出「盘中快照，净值/预览只在收盘场次计算」，
该日期要到 11/10 收盘采集后才会推进——这是正确的策略口径而非停更故障，
盘中拿瞬时价计算年度收益反而是错的。

**回归**：Python 264 / 发布门禁 64 / Node 42 / YAML 23 全绿；`trading_window.py
--self-test` 15 项 OK。新增 `test_backfill` 对盘前 / 盘中 / 收盘后 / 周末四种时段的
派发断言、盘中与收盘告警正反两组断言、盘中快照早发现 3 项，以及工作流层
「开盘即同步」「自愈补采也同步且盘中不唤醒 Neon」
「不带 as_of 的 dispatch 必须过日历」的结构守卫。

## v6.8 ｜ 2026-11-10 ｜ 关键采集自愈闭环、身份裁定入库、读源自动降级

**线上症状**：移动端顶部「行情更新超时」、主卡片「建议待更新」、收益「截至 11/06」。Turso 14 个 key 全部停在 11/05~11/06，11/09 周一整天数据一次都没采到。

**四个串联断点（实测，非推测）**

1. GitHub scheduled 事件大幅延迟：`50 21 * * 1-5`（计划 UTC 21:50）实际 11/10 03:49 UTC 才跑；`trading_window` 按**实际执行时刻**判定，输出 `已收盘 410 分钟，超出 closing 采集窗口` → `allow=false`。
2. 看门狗确实检测到 `行情停更 84.6 小时` 并派发了 `quotes.yml` 自愈补跑（run `42792327630`），但该 dispatch 没有 `--critical`，`egress_budget.py` 处于 `freeze` 档（`19784.7 / 3000 MB`）→ `allow=false` → 采集步骤 skipped。
3. `db-sync.yml` 收盘同步在 **21:10 UTC**，比 `quotes.yml` 的 **21:17** 收盘采集还早，同步的永远是前一天数据。
4. 采集 job 只有 `timeout-minutes: 4`；500+ 标的分批抓取 + 缺失报价佐证修复实测跑到 4 分钟被硬砍（两次补采都在采集途中 `canceled`）。

**修复（勿回退）**

- `trading_window.py`：新增 `opening` 任务（按已复核日历的开盘时刻 +25~45 分钟，DST 自动）、`latest_closed_session()` / `closing_as_of()`；`closing --late-ok` 允许 GitHub 延迟 12 小时内按目标场次补采并输出 `as_of`；`--gate` 增写 `task` / `as_of` / `critical`。**`late_ok` 默认关闭**，保持「北京 6-20 点不采集」原语义。
- `live_quotes.py`：新增 `--as-of` 逻辑时间（贯穿日历/成分股/报价时间戳校验，`collected_at` 仍用真实时间留审计）；边界 fail-closed：未来、无时区、非交易日、非收盘后窗口、超过 20 小时一律拒绝。
- `quotes.yml`：新增 `0 14` / `0 15` 两条开盘后 30 分钟关键 cron（覆盖 EDT/EST）；关键 cron 与 dispatch 一律 `--critical` 且 dispatch 带 `TRADE_FORCE_BUDGET=1`；采集透传 `as_of`；job 超时 20 分钟、采集步骤 14 分钟并自动重试一次；收盘采集成功后立即 `gh workflow run db-sync.yml -f targets=turso,neon`（`permissions.actions: write`）；**push 不再无条件放行**，只跑回归，避免盘前误采集。
- `db-sync.yml`：收盘同步 `10 21` → `55 21`（晚于 21:50 采集兜底）。
- `selfheal.py`：派发行情补跑带 `critical=true` + `as_of`；冷却只统计 `workflow_dispatch`（原先盘中每 30 分钟的 schedule 会把自愈永久饿死）；目标场次超过 20 小时不再派发无效补跑。
- `watchdog_site_check.py`：除 72 小时兜底外，按已复核日历在**收盘后 90 分钟**即发现当日数据缺失（周末不误报），让自愈当场介入。
- **身份裁定入库**：13 条 `exclude_reviewed` append-only 写入主库（run `42827414517`），`IDENTITY_RESOLUTION_VERIFIED rows=13 released=13`；DRY_RUN 复核 `financial_data_changed=false`、6 张金融表哈希不变、26 项门禁回归 OK；随后 DRY_RUN 返回 `already_online`，证明幂等未重复写。6 只（CBE/COV/PARA/PCL/SBNY/TIE）外部 SEC 佐证仍标 `partial`，仅影响文档完备度，不改变「不解锁价格序列」的裁定范围。
- **读源自动降级**：`sync_site_dataset.py --read-source auto`（默认）在主库不可读时自动切 Neon 持久副本；`turso_quotes_ts()` 防回退守卫——候选行情时间戳不比 Turso 现有数据新、或时间戳缺失、或 Turso 读不到，一律 fail-closed；降级时跳过主库 `sys_event` 回执，不伪造健康证据。**写侧仍绝不自动切换**：`DB_TARGET` 默认 `supabase`，双主写入会产生无法合并的分叉，提升/回切必须人工单向回放。

**回归**：Python 254、Node 42、YAML 23、发布门禁 64 全绿；新增 `test_backfill.py`（24 项）与 `test_read_failover.py`（12 项）。

**已知限制（不可称为 100%）**

- 11/09 收盘数据缺口**无法用实时接口补回**：11/10 盘前新浪 `gb_spy` 的 `f26`（前收价）被写成现价 752.69，而涨跌额仍为 17.40，`parse_us` 的三字段一致性校验拒绝 → `No verified SPY source timestamp`。在线挂牌只保留最近一个场次，历史快照需从已封存的日线事实另行重建。页面会一直显示到 11/10 收盘采集成功为止。
- Supabase PostgREST 仍 402 `exceed_egress_quota`，须等 2026-11-28 计费周期重置；当前访客读 Turso、写走 CI 的 PG 直连。
- `每日全量更新` 的 IR/JCI `historical_lineage.require_complete_history()` 第二道 fail-closed 门禁仍在，与本次 13 条裁定的 `db_ref.require_unquarantined_candidates()` 是两回事。
- GitHub Actions 平台级 schedule 延迟无法消除，只能靠「多关键时刻 + 延迟补跑 + 自愈 + 看门狗早发现」缩小窗口。

## v6.7 ｜ 2026-11-08 ｜ 修复发布门禁跳过导致 Pages 未部署

**问题**：`18a1517`（v6.6）push 后，「网页发布」run `42415082350` 显示 **`build` success / `calendar_gate` skipped / `deploy` skipped**。job 级 `if: github.event_name == 'schedule'` 让门禁 job 在 push 事件被跳过；GitHub Actions 中「被跳过」会沿 `needs` 链传播给下游，于是 `deploy` 不执行、Pages 没部署。更具迷惑性的是 workflow 总体结论仍为 `success`，单看绿灯完全发现不了。线上复核确认：`data/cloud.json` 不含 `calendar`，`assets/app.js` 不含 `easternParts` / `setExchangeCalendar` —— 改动只在仓库里，没到访客端。

**设计口径（勿回退）**：门禁 job 必须**始终运行**，事件判断交给脚本。

- `ui-publish.yml`：删除 `calendar_gate` 的 `if:`；门禁 step 补 `SCHEDULE: ${{ github.event.schedule }}`；`trading_window.gate()` 对非 `schedule` 事件直接返回 `allow=true`（`manual` 分支），只把结果通过 `outputs.allow` 传给 `build` 的 job 级 `if`（保留 `!cancelled()` 兜底）。这样 push / dispatch 随时能发布，schedule 休市日仍正确不发版。
- **新增结构回归** `test_trading_window.test_publish_gate_never_skips_the_deploy_chain`：纯文本解析工作流（不引入 PyYAML 依赖），断言 `calendar_gate` 无 job 级 `if`、含 `EVENT_NAME` / `--gate` / `outputs.allow`，并遍历 `deploy` 的整条 `needs` 链，禁止「只在 schedule 运行」的 job 级 `if`、要求所有 `if` 带 `!cancelled()`。同时把 `test_trading_window` 接入发布工作流的 Python 门禁，让守卫真正守在发布路径上。
- 本地模拟三种事件：push → `allow=true`；schedule 交易日 → `allow=true`；schedule 感恩节休市 → `allow=false`（本就不该发版）。

**验收**：发布 run `42415751992` 的 `calendar_gate` / `build` / `deploy` 三个 job 全 success；线上 `data/cloud.json` 含 `calendar`（XNYS、29 休市日、5 半日、`evidence_sha256` 与本地证据一致、无 `a=rw` 写 token），`assets/app.js` 含 `easternParts` / `setExchangeCalendar` / `isTradingHours`，静态资源版本 `89a45221`；无头 Chrome 渲染线上 index：旧误报文案 0、`data-alert` / `data-notice` 元素 0，SPY / 收益 / 持仓正常。全量 Python **214** 项 OK、发布门禁 **64** 项 OK、Node **42** 项 OK、23 个 workflow YAML 全可解析。

> 经验：改发布链路后，**必须抓一次线上 `data/cloud.json` 与 `assets/app.js`** 才算验收完成，不能只看 workflow 绿灯。

## v6.6 ｜ 2026-11-08 ｜ 交易时段门禁：非交易时段与 NYSE 休市日不采集

**用户问题**：非美股交易时间（北京 6–20 点）与美国法定节假日是否都不用采集更新？能否对接免费节假日接口、隔离并纳入策略？

**调研结论**

- 项目**已有**权威口径：`market_calendar.py` + `sql/111_verified_exchange_calendar.sql`，人工复核的 NYSE 官方 2026–2028 日历，带 `evidence_sha256`、append-only 证据、含全日休市与 13:00 半日交易，DST 由 `zoneinfo` 处理。策略计算一直用它。
- **缺口在调度层**：`quotes.yml` / `db-sync.yml` 的 cron 只写 `1-5`（只排周末），认不出 NYSE 休市日；`live_quotes.collect()` 也不检查 `refresh_due`。感恩节、Good Friday 等照样每 30 分钟连库、照样唤醒 Neon。另有 `02:17 UTC` 补跑（北京 10:17）与周末 `05:00 UTC` 心跳（北京 13:00）落在北京白天；前端 `isTradingHours()` 只看 UTC 星期与小时，节假日仍按 60 秒轮询。
- **免费接口不能直接当生产数据源**：实测 Nager.Date `api/v3/PublicHolidays/{year}/US` 免密钥可用，但它是联邦 / 州公共假日，与 NYSE 系统性不同：
  - Good Friday（2026-04-03）NYSE 休市、联邦不放假
  - Columbus Day（10-12）/ Veterans Day（11-11）联邦放假、NYSE 照常开市
  - 13:00 半日交易（11-27、12-24）联邦日历完全没有
  - 年末 12-31 遇周六元旦，NYSE Rule 7.2 通常不补休
  直接拿来跳过会漏采两个完整交易日，又漏掉 Good Friday 休市。

**设计口径（勿回退）**：日历判定与策略计算**完全隔离**；生产判定只用已复核 NYSE 日历；免费接口只做年度漂移核对。

- 新增 `research/exchange_calendar.json`：把已复核日历抽成纯数据，内容逐字一致（证据 sha256 `7ae1e571…` 不变），`install_exchange_calendar.py` 改读它，成为「数据库证据 / 调度门禁 / 前端配置」的单一来源。
- 新增 `trading_window.py`（纯标准库、只读、零数据库依赖）：按美东时间判定交易日与时段，支持 `intraday / closing / catchup / publish / heartbeat` 窗口，`--gate` 输出 GitHub Actions 变量。**fail-open**：日历缺失、损坏、超出覆盖范围一律照常采集；手动 / push / dispatch 不受约束；`TRADE_FORCE_COLLECT=1` 可强制放行。
- **调度接入（只隔离实时链路）**：`quotes.yml`、`db-sync.yml` 前置门禁（仅 schedule 生效），非交易日不连主库、不唤醒 Neon；`ui-publish.yml` 新增 `calendar_gate` job，定时发布只在交易日跑，push / 手动照常。原 `02:17 UTC` 补跑迁到 `21:50 UTC`（北京 05:50）并入收盘兜底，周末心跳迁到 `21:00 UTC`（北京 05:00）。
- **刻意保留、不停**：历史回填（`collect-*.yml` / `daily-backfill.yml` / `backfill-prices.yml`）、整库备份、看门狗、数据校验、月度选股——这些不依赖实时行情，且刻意安排在非交易时段避开高峰；一律停掉会造成历史数据缺口与监控失明。周末低频心跳保留（数据不变时 0 行写入的复制一致性校验）。
- 新增 `research/check_public_holidays.py` + `.github/workflows/calendar-check.yml`：每季度拉 Nager.Date 当年 + 未来 2 年，与已复核日历对齐，白名单化已知差异（用复活节算法识别 Good Friday），未知差异或日历覆盖不足时退出码 1 提醒人工去 NYSE 官方复核，**绝不自动改写证据**。本地实测 2026–2028 `status=ok`、零待复核。
- 前端：`site_build.write_cloud_config()` 把日历（含证据哈希）随公开 `cloud.json` 发布；`app.js` 的 `isTradingHours()` 改用美东 + NYSE 日历判定，节假日与半日自动降频；日历不可用时 fail-open 回退旧 UTC 逻辑。
- 回归：Python 189 → **213**、CI 门禁 50 → **51**、Node 40 → **42**、YAML 22 → **23**；门禁自检 10/10，并与 `market_calendar` 逐点对拍；`verify_replication.py` `PROBLEMS=0`；E2E 失败 0；线上故障演练 OK。

## v6.5 ｜ 2026-11-08 ｜ 访客提示语义治理：冗余切换不再误报故障

**问题**：移动端顶部常驻红条「主数据库暂不可用，已自动切换到备用数据库（turso）」。主库免费额度耗尽返回 402、浏览器自动改读 Turso 实时备库，是设计内的计划路径，但页面把「用了哪个端点」直接当成「是否故障」，于是每次正常访问都弹故障告警。

**根因（三处）**
- `DSH.dataStatus()` 只按 `activeType === "turso"` 得出 `mode=backup`，`showSourceNotice()` 据此无条件建红色横幅；`degraded` 又是「曾经失败过」的残留标记，未随恢复清理。
- 横幅逻辑分散在 `showSourceNotice` / `checkFreshness` / `showDegraded` / `health` 四处，各自 `createElement`，互相覆盖且恢复后无法移除。
- 熔断只存在内存里，刷新页面就重新撞一次主库 402，白白消耗免费 egress 并拖慢首屏。

**设计口径（勿回退）**：**冗余对访客应当无感**。端点类型只是路由诊断信息，不构成访客可见状态；唯一依据是数据健康度。

- `app.js` 新增 `level`（`healthy` / `degraded` / `offline`）与统一提示状态中心 `reportNotice` / `clearNotice` / `renderNotices`；`mode` 保留为诊断用的路由快照。所有来源共用一个 `#serviceBanner`，任一来源恢复即重算并自动移除；`health` 这类辅助 key 取不到不再把整页判为离线。
- `page.js` 删除 `showSourceNotice()`，改为单一 `renderServiceNotice()`：核心数据缺失（`error`）、行情停更与云端健康异常（`warn`）、全部端点不可用且只能展示最近缓存（`info`）才提示；正常态零横幅。页脚不再标注「备用数据库」，仅真用缓存时标注「最近缓存」。
- `dashboard.css` 新增 `.data-notice` 中性蓝灰样式，非故障告知不再借用红色告警色。
- `402/429/5xx` 熔断带过期时间写入 `localStorage`，成功即清除：额度耗尽期间跨刷新不再重复撞主库，也不永久锁死主库。
- 顺手把 `health` 检查改为显式 `window.DSH`，不再依赖「window 属性自动成为全局变量」的隐式行为（严格模式/模块化/测试沙箱一致）。

**回归**：Node 40 项（新增 10 项覆盖「备库健康零提示 / 真实异常仍告警 / 恢复后清除 / 熔断跨刷新 / 旧文案退场」）；Python 189 项、CI 门禁 50 项、22 个 YAML 全绿；`verify_replication.py` `PROBLEMS=0`；线上 E2E 失败 0；`failover_drill.mjs --online` 仍 `FAILOVER_DRILL_OK`。

## v6.4 ｜ 2026-11-06 ｜ 在线单源、排名管线修复与失效项清理

**在线管线故障修复（P0）**
- `prepare_live_ranking.py` 的 `previous` 变量在行情分支被 `q['previous_session']` 覆盖，随后按二元组解包，导致 504 只标的全部报 `too many values to unpack (expected 2)`、`stored=0`，排名证据链断裂并触发 `Incomplete current universe context`。该工作流自 11-05 18:50 UTC 起连续失败，是移动端「数据未就绪」的上游根因。现拆分为 `previous` / `previous_session` 两个变量。

**展示数据源统一（在线单源）**
- 新增 `sql/122_site_dataset.sql`（`site_dataset` 表 + `v_site_dataset` 只读视图 + RLS）与 `publish_site_dataset.py`：把构建期生成的全部展示数据写入在线库，并从 Pages 产物中剔除（`--prune`）。
- 前端 `DSH.json` 除 `cloud` 引导配置外，所有数据集改为读 `v_site_dataset`；`health` 提示、中文名、行业、曲线、逐年明细不再依赖线下 JSON。双源不一致导致的「移动端数据未就绪 / 桌面正常」路径被消除。
- 两条发布路径（`ui-publish.yml` / `monthly-pick.yml`）均改为「先建表写库、再剔除静态数据、最后上传」，避免部署与在线数据可用之间出现白屏窗口。
- `publish_ui.py` 在静态数据已下线的情况下允许 404 跳过逐字节比对，仍保留本地快照作为迁移源。

**界面**
- 持仓明细、次年预览、逐年明细统一标注 GICS 行业（中文名 + hover 全称），行业映射由 `static/sector_frozen.json` 与 `sector_overrides.json` 合并注入在线库。
- 异常态文案改为「在线数据源暂不可用」并显示最后一次请求错误，便于定位。
- 移除 `renderQuality()` 死代码（目标元素与 `quality.json` 均不存在）。

**清理（均先做引用验证）**
- 物理删除 4 个零引用死资源：`site_src/assets/{app,page,theme}.css`、`output/db_viewer.html`。
- 删除 `site_build.py` 的 `build_report()` / `_replace()` / `LIVE_*` 常量（依赖不存在的报告文件且从未调用）。
- 归档 47 个一次性/过时文件至 `_archive/2026-11-06/`：25 个 applied/rollback/verification 回执、13 份一次性审查记录、7 张零引用图片、过时的 `db/schema.sql` 与 `docs/DATABASE.md`；同步修正 5 份现行文档中的引用。
- 只读核对线上表：`db/schema.sql` 中 10 张表线上从未创建（404），27 张表/视图在线可读，2 张内部表 anon 不可读。**线上未删除任何表**；现行结构以 `sql/*.sql` 21 个迁移脚本为准。

## v6.3 ｜ 2026-11-05 ｜ 全链路审查修复（不改动策略参数与历史业绩）

**安全**
- 移除 `docs/CHANGELOG.md` 中的第三方 API 明文凭据；`output/_legacy_backup/` 8 个数据库迁移前快照移出版本控制并加入 `.gitignore`（凭据字段在工作区已脱敏）。**仍需轮换凭据并 purge git 历史**，见文末交接说明。
- `docs/` 是 Pages 发布根目录，`monthly-pick.yml` 现在会在上传前剔除所有 `*.md`，避免内部文档被公网读取。
- `site_build.py` 删除「回退读取私密 `output/_supabase.json`」分支，只认 `site_src/cloud.json` 且校验必须是 publishable key。
- `selftest.py` 新增产物凭据扫描，明文凭据进 Pages 产物即失败。

**数据可信度（统一 fail-closed）**
- 历史锁定：`monthly_pick.py` / `strategy_history.py` 的信号历史、年度锁定、冻结选股快照读失败一律非零退出，不再以空列表继续并覆盖写回；`q_off` 数据不足不再退回当月重算年度基准。
- 年度结转：`carry_over` 不再被 `--refresh` 覆盖，新年份会写回冻结快照，历史年份仍沿用冻结结果。
- 漂移闸门：`variant_b.py` 基线读取失败返回阻断项、移除 `BASELINE_MODE=observe` 豁免；`selftest.py` 同步移除豁免。
- 自检：新增 `strict_fail()`，14 处「校验本身抛异常」由警告改为失败（本地可用 `SELFTEST_ALLOW_WARN=1` 显式降级并留痕）。
- CI：`data-check.yml` 质量门禁不再 `continue-on-error`、报告提交改 `if: success()`；`collect-full.yml` 四处校验改为阻断式。

**构建与产物**
- 修复 `site_build.py` 缩进缺陷：`docs/data/history.json` 与 `docs/signals.html` 不再被误放进 `except`，正常构建必定产出。
- 新增产物契约自检：页面与 8 份关键 JSON 必须存在、可解析、非空。
- 资产哈希只覆盖页面真正引用的 3 个资源，死 CSS 不再触发全站缓存失效。
- 插值净值显式标记：曲线写入 `degraded` / `synthetic_months` / `curve_note`，页面在历史曲线下展示说明（年末点仍为真实复利，历史业绩数字未变）。
- `selftest.py` 的 2026 硬编码日期改为按当前年份动态生成。

**界面**
- 异常态告警条从旧深色主题内联样式收敛为设计 token（对比度 1.33:1 → **8.02:1**，满足 WCAG AA）；三处 JS 统一用 `.data-alert`。
- 重定向空壳页与注入导航改为暖白主站配色，去掉跳转时的黑屏闪烁；导航 active 高亮修复。
- 曲线插值说明、`.gitignore` 编码（GBK mojibake → UTF-8）、若干确定性缺陷（`datafeed.py` 缺 `import sys`、`db_prices.py` 未定义 `PRIORITY`、`equity.py` 重复键、`variant_b.py` 死代码）。

**文档**：README / RUNBOOK / KNOWN_ISSUES 的自检项数、测试清单、目录结构与业绩口径统一；不再写死校验项数。

## v4.6 ｜ 2026-10-31 ｜ 默认改为全年成分

- 首页默认口径改为**全年成分**（Tab 顺序也调成 B 在前）。
- 去掉 Tab 旁的解释文案（「上一年整年都在指数内才可入选」等），界面只留两个切换按钮。
- 口径选择改用新键 dsh.variant.v2，避免旧选择影响默认值。
- consistency_check.py 支持指定口径（A / B），两种口径各跑一遍 22 项校验。

## v4.5 ｜ 2026-10-31 ｜ 冻结口径 B 的输入快照

**问题**：同一份代码，本地算出 +7088%，CI 算出 +5955%。
根因是 datafeed.load_members() 超过 7 天会从网络刷新，CI 与本地拿到的
成分表/行业表不是同一份 → 「全年成分」的池子不同 → 历史被算出两个版本
（2010 的 XL/THC/F vs THC/F/FCX，2022 的 DVN/MRO/FTNT vs DVN/FTNT/F）。

**修复**：
- 新增 freeze_fixtures.py，把成分表与行业映射冻结到 static/members_frozen.csv
  与 static/sector_frozen.json（1262 行 / 513 只）。
- variant_b.py 优先读冻结快照，本地与 CI 结果逐位一致。
- selftest 增加「冻结快照存在」检查。
- 升级成分数据时显式运行 python freeze_fixtures.py 并提交，结果可复现。

## v4.4 ｜ 2026-10-31 ｜ 口径 B 数据一致性收口

- **曲线末点对齐累计收益**：月度点只决定形状，年收益以逐年真实收益串联，
  避免某只票某月缺数据导致整年变 0（线上曾出现末点 59.5× 与 summary 71.9× 不一致）。
- 最大回撤字段补齐 worst_intra（页面读这个键，此前显示 -0.0%）。
- selftest 新增 2 项：曲线末点 ≈ 累计收益、最大回撤字段存在。

## v4.3 ｜ 2026-10-31 ｜ 口径 B 曲线改为月度

- 原来每年只有 1 个点（16 点），折线生硬、横轴刻度也不自然；
  改为**每月一点（192 点）**，与口径 A 完全同密度：组合价值按月连乘，基准按 SPY 月度。
- 最大回撤随之按月度序列计算（-31.8% → **-37.9%**，更能反映年内真实回撤）。
- selftest 新增 2 项：曲线点数 ≥150、基准线非空。

## v4.2 ｜ 2026-10-31 ｜ 口径 B 补齐回撤与基准

- 逐年回撤字段与 A 对齐（dd），此前因字段名不一致全部显示 -0.0%。
- 补齐基准：逐年标普收益、曲线基准线、同期标普累计（+512%）。
- 修正累计收益：此前 summary 与实际复利不一致（+5855% → **+7088%**，已用独立复利校验）。
- 月度工作流也加入 B 的两步，避免只在行情工作流里更新。
- selftest 新增 2 项：逐年回撤齐全、同期标普非空。

## v4.1 ｜ 2026-10-31 ｜ 新增第二口径（全年成分）

新增可切换的第二种演算口径，页面结构与 A 完全一致，只是排名池不同：

| 口径 | 排名池 | 2026 持仓 | 2026 至今 | 全周期 |
|---|---|---|---|---|
| A 时点成分 | 排名日当天在指数内 | WDC/MU/HOOD | +86.81% | +5059% |
| B 全年成分 | 上一年整年都在指数内 | WDC/MU/WBD | +104.92% | 见页面 |

- 新增 `variant_b.py`：按「全年成分」重算 16 年回测、当年持仓、次年预览，
  产出 `docs/data/b/*.json`。
- 首页顶部加「时点成分 / 全年成分」Tab，选择记在本地；两套数据各自独立渲染。
- 流水线新增两步：`variant_b.py` + 用 B 的信号重算净值（`EQ_SIGNAL/EQ_OUT` 环境变量）。
- selftest 增加口径 B 的 5 项校验（3 只、权重和、行业上限、年份数、规则说明）。

## v4.0 ｜ 2026-10-31 ｜ 修复净值停滞（交易日历以持仓为准）

**问题**：净值与当期收益停在上一交易日（10-29），而个股行情已到 10-30。
根因是 equity.py 的交易日历**只用 SPY 日线**，而新浪 SPY 偶尔比个股晚一天更新 —— 整条曲线因此不前进，
表现就是「收益数字不会自动变化」。

**修复**：
- 交易日历改为「持仓股票日期的并集」，基准 SPY 缺失时用前值回填。
- 新增门禁：净值必须跟上最新收盘交易日（last_session ≥ quotes.session）。
- DSH.today 的盘中/收盘判断改用 quotes.intraday（不再用「45 分钟内」猜测），
  收盘后页脚正确显示「收盘」，也不会把当天涨跌重复叠加。

## v3.9 ｜ 2026-10-30 ｜ 页面自动刷新

- 页面打开期间每 **60 秒**自动拉一次最新行情（DSH.jsonNoCache 绕过内存缓存），
  时间戳变化就重绘 SPY / 今日 / 当期收益 / 次年预览，无需手动刷新。
- 仅在前台且无并发请求时执行，失败静默重试，不打扰阅读。

## v3.8 ｜ 2026-10-30 ｜ 修复前端脚本被缓存

**问题**：bust_cache() 只给 app.css / app.js 加版本号，page.js 与 page.css / 	heme.css
始终以无版本号的方式被引用 —— 浏览器会一直用本地缓存的旧脚本，所以「当期收益盘中实时」这类
改动上线后，老用户看到的仍是旧行为。

**修复**：
- 版本哈希覆盖 app.css、app.js、page.css、page.js、	heme.css。
- 所有页面引用统一带 ?v=<哈希>，脚本一改哈希就变，浏览器必然重新拉取。

## v3.7 ｜ 2026-10-30 ｜ 当期收益改为盘中实时

**问题**：当期收益只按「已收盘交易日」计算，盘中一直显示昨天的数字，而「策略今日表现」在实时跳动 —— 两者脱节，看起来像不更新。

**修复**：
- quotes.py 新增 intraday 标志（美东 09:30–16:10 工作日为 true）。
- 页面在盘中用 (1 + 收盘收益) × (1 + 今日涨跌) − 1 展示当期收益，并注明「含今日 −5.61%（收盘 +99.45%）」；
  收盘后自动回退到收盘值，避免重复计算。
- 总市值 / 累计盈亏同步为盘中口径，与「今日」一致。
- 一致性检查按口径分别校验：盘中用叠加公式，收盘用净值。

**自动化巡检结论**（逐项）：
| 元素 | 更新频率 | 状态 |
|---|---|---|
| 顶栏 SPY / 涨跌 | 每 5 分钟 | ✅ |
| 策略今日表现 | 每 5 分钟 | ✅ |
| 当期收益 / 市值 / 盈亏 | 每 5 分钟（盘中叠加） | ✅ 本次修复 |
| 仓位建议 / 均线 | 每次运行 | ✅ |
| 当年策略明细 | 每 5 分钟 | ✅ |
| 次年策略预览 | 每 5 分钟 | ✅ |
| 历史收益回测 / 逐年明细 | 收盘后（日频） | ✅ 设计如此 |
| 下次换仓日期 | 年度结转时 | ✅ |

## v3.6 ｜ 2026-10-30 ｜ 视觉主题与 GitHub 治理

- **主题 v2**：深海军蓝底 + 极光渐变（28s 缓慢漂移）+ 玻璃卡片 + 青紫渐变标题条；
  金色仅用于品牌与首屏结论卡；三级文字提亮至 5.04:1 满足 AA。
- 背景改为「实色兜底 + 固定渐变层」，修复超长页面下半部变白。
- 停用两个噪音 Issue：月度信号推送（与站点重复）、数据质量告警（Yahoo 不可达导致一致率天然偏低）。
- 新增 docs/GITHUB.md：工作流、并发、门禁、Issue 策略、密钥、常用命令。

## v3.5 ｜ 2026-10-30 ｜ 卡片命名与布局复核

- 「全周期累计收益」改名「**历史收益回测**」，「全周期逐年明细」改名「**逐年回测明细**」，形成上下游关系。
- 卡片标题最终形态：当年策略收益 / 当年策略明细 / 次年策略预览 / 历史收益回测 / 逐年回测明细。
- 跨年结转复核：2027–2030 四个日期仿真全部通过（基准月、建仓月、归档年份、预览定稿）。
- 布局复核：1440 / 1024 / 768 / 390 / 360 五个宽度均无横向溢出，内容宽随断点自适应。

## v3.4 ｜ 2026-10-30 ｜ 白话文案与移动端

- 「大盘开关」改为「**仓位建议**」，副行直白写「SPY 769 高于均线 730」。
- 今日卡标题改为「**策略今日表现**」；盘中/收盘状态并入页脚（全页仍只有一个时间戳）。
- 持仓卡标题「**当年策略明细**」，预览卡标题「**次年策略预览**」——都用相对表述，跨年无需改文案。
- 移动端密度优化：卡片内边距收紧、持仓副行合并为「172.27 → 395.41」单行、行高从 ~90px 降到 66px。
- 曲线图：SVG 宽度跟随容器（桌面不再被放大）、轴字号 11px、首尾标签向内对齐、窗口变化自动重绘。

## v3.3 ｜ 2026-10-30 ｜ 版式与细节

- 桌面端保持**单列居中**（760px）；双列栅格实测两侧留白与高度参差更差，已回退。
- 持仓行结构修正（7 列栅格）；序号最终去掉（用户要求简洁）。
- 零值显示：`0.00%` 不再带 `+`，且用中性色（避免开盘瞬间显示成红色上涨）。
- 客户端新鲜度红条：超过 26 小时显示「行情已 N 小时未更新」。

## v3.2 ｜ 2026-10-30 ｜ 动态性收口

- 持仓卡底部去掉多余年份前缀：「2025-12 选出 · 建仓 2025-12-31」。
- **客户端新鲜度判断**：页面按用户当前时间对比 quotes.ts，超过 26 小时直接显示红条
  「行情已 N 小时未更新」——此前只读构建时的 health.json，管线一停会永远显示正常。
- 新增门禁：页面不得出现写死日期（20xx-xx）；一致性检查校验页面上每个日期都能追溯数据源、
  卡片标题年份随数据变化、今日状态只能是盘中/收盘。

## v3.1 ｜ 2026-10-30 ｜ 版式与品牌收尾

- 品牌：`LEADER·QUANT`（纯英文标识），浏览器标题 `LEADER QUANT`。
- 单页六卡：今天该做什么 / {年} 年策略收益 / 当前持仓明细 / {次年} 年可能持仓 /
  全周期累计收益 / 全周期逐年明细。
- 卡片标题统一 `.card-title`（15px / 600），说明文字统一右下角 `.card-foot`。
- 持仓列顺序：代码 → 权重 → 建仓价 → 现价 → **市值 → 涨跌 → 盈亏**。
- 曲线：**策略线红色**、标普灰；X 轴**按年**打刻度；右下角图例；描边加粗、去标签重叠。
- 全页只保留一个时间戳（页脚）；红涨绿跌覆盖涨跌、金额、回撤。
- 股票中文名移出列表（避免与成本/现价堆叠），中文名映射仅用于预留。

## v3.0 ｜ 2026-10-29 ｜ 数据正确性与口径重构

### 修正（会改变已公布业绩）

| 项 | 修正前 | 修正后 | 原因 |
|---|---|---|---|
| 2026 年度持仓 | LITE / WDC / HOOD | **WDC / MU / HOOD** | LITE 于 2026-03-23 才纳入标普 500，排名日（2025-12）还不是成分股——**未来函数** |
| WDC 12 月涨幅 | +188.9% | **+284.6%** | 2025-02 分拆 SanDisk 的除权未处理 |
| 当期策略收益 | +75.76% | **+104.72%** | 上述两项修正 |
| 全周期累计 | 6031% | **5059%** | 补全 10 只已退市成分股的 GICS 行业后，行业约束首次真正生效 |
| 全周期年化 | 29.34% | **27.95%** | 同上 |

行业约束生效后，8 个年份结果变化（2010/2011/2013/2015/2016/2021/2022/2023），
2023 年由 OXY/HES/MPC 变为 OXY/HES/FSLR。重算后 16 年零违例。

### 修复

- `splits.json` 被 `save_splits()` 整体覆盖 → 改为**合并写入**，人工维护的公司行为不再丢失。
- 选股改用**排名日的时点成分股**（新增 `members_at()`），杜绝未来函数。
- `equity.py` 不再用当前敞口回填历史（此前开关一翻转历史收益就变）。
- 规则文本与净值实现对齐：**满仓持有**，减半为可选风控（未纳入回测）。
- 新增 10 只退市票的 GICS 行业（`static/sector_overrides.json`）。

### 卡片标题与信息层级

- 卡片标题统一为 .card-title（15px / 600 / 白），全站同一风格。
- 持仓卡标题改为「{年} 年持仓」，年份随结转自动变化；去掉右上角重复的建仓时间。
- 回测明细标题改为「全周期逐年明细」，与上方「全周期累计收益」形成上下游关系。

### 视觉修整

- 移除股票中文名，只保留代码，避免与建仓/现价堆叠。
- 今日 / 大盘开关两卡等高等宽、字号与行距统一，「SPY 768 / 730」不换行。
- Logo 只保留 LEADER·QUANT 英文标识。
- 曲线图：留白加大、去掉与 Y 轴重叠的首个日期标签、加右下角图例（策略 / 标普 500）、描边加粗。

### 品牌与版式

- SPY 全站同一口径：顶栏与「大盘开关」都用实时价，不再出现两个不同数值。
- 持仓与预告显示中文名（行情源无中文时用 `static/name_zh.json` 兜底）。


- 品牌恢复 **LEADER·QUANT** 英文标识，右侧加金色宋体副标「静待花开」（原「美股动量策略」四字撤掉）；浏览器标题 LEADER QUANT · 静待花开。
- 卡片结构统一：左上标题、右下说明（.card-foot 右对齐），年度卡标题改为「回测效果」。
- 可读性：标签 12px、表格 14px、行距放宽；图表轴字号随移动端放大（opts.fs/opts.w）。
- 修复图表坐标：X 轴按年月显示（26/01），Y 轴按倍数显示（1.9×、23×）。

### 时间戳收敛

- 卡片内与顶栏不再显示时间；全页只在页脚保留一个自动更新时间（北京）。
- 一致性检查新增断言：全页时间戳数量 ≤ 1。

### 排版与配色统一

- 次要信息（盘中/收盘、时间、口径）下沉到卡片底部小字行，正文只留关键数字。
- 关键数字与标签一律单行（nowrap），不再出现「现价」与数字分行的错位。
- 红涨绿跌全面对齐：顶部 SPY 涨跌、今日金额、最大回撤均按负=绿/正=红。
- .sub 会覆盖语义色的老问题修复（.sub.up/.down 显式声明）。

### 年份标题全部动态化

- 「{年} 年策略收益」「{年} 年可能持仓」「{年-1}-12 选出 · {年} 全年持有」均由数据推导。
- 全周期区间改为 summary.start–end · N 年，不再写死 2010–2025。
- 新增门禁：页面 HTML 不得出现写死的年份区间或「20xx 年」。

### 新增：明年持仓预览

- 新增 `preview.py`：按「上年 12 月末 → 最新价」的复权涨幅，实时算出次年可能的 3 只，
  与正式选股同规则（股价 ≥ $5、同行业 ≤2 只、该行业 ≤60%）。
- 页面新增「{次年} 年可能持仓」卡片（年初至今涨幅、行业、名次）。
- 数据异常防护：单月 8 倍以上跳变（且无拆股登记）自动剔除，名单写入产物。
- `splits.json` 清理：775 条自动挖掘记录无法通过日线校验，仅保留人工确认的 WDC 分拆。

### 结构重构（单页 H5）

- 四个独立页面合并为**单页纵向卡片流**（今日 / 当期 / 持仓 / 全周期 / 年度），无 Tab、无跳转、无隐藏内容。
- 旧的 portfolio.html / strategy.html / signals.html 改为跳转回首页。
- 新增 assets/page.js（渲染）与 assets/page.css（布局）；dashboard.py 不再生成独立信号页。
- 校验收敛：selftest.py（36 项）+ consistency_check.py（16 项）；旧的多页测试标注 DEPRECATED。

### 产品

- 命名三层规范化：**全周期** / **{年份}** / **今日**，同一指标全站只出现一次。
- 首页砍掉逐只持仓卡，只留一行摘要（持仓明细只保留在账户页）。
- 历史信号页重写为**一张年度表**（去掉月份选择器、大盘开关、跟踪模块等重复信息）。
- 账户页标题改为「2026 年当期策略表现」，建仓日提到卡片显著位置。
- 移除了页面上的过程性/元信息（"同一口径""理论账户""无未来函数"等）。

### 工程

- 新增 `selftest` 门禁：持仓锁定一致、持仓必须为排名日成分股、账户收益 = 净值曲线。
- 新增 `verify_signal.py`：不复用选股代码的**独立重算复核**。
- 新增 `consistency_check.py`：跨页口径自动比对（14 项）。
- 调度提速：盘中 **每 5 分钟**（原 15 分钟）。
- 文档体系建立：PRD / ARCHITECTURE / DATA_DICTIONARY / DATABASE / RUNBOOK / KNOWN_ISSUES。
- 清理：删除一次性脚本、临时截图、失效页面（plan/about/nav）、失效文档（CLOUD_SYNC）。

### 阻断级问题修复（B1–B3）

- **B1** 净值末端不再掺入盘中价：只使用已收盘交易日（美东 16:10 判定），equity.json 增加 last_session。
- **B2** 并发互斥：三个 workflow 共用 concurrency: trade-pipeline；git push 失败会重试并可致失败，不再静默丢写。
- **B3** 失败可见：发布 health.json + 页面红条 + 失败自动开 Issue + 4 项健康门禁。

### 已知未修

见 [KNOWN_ISSUES](KNOWN_ISSUES.md)：B1（净值末点掺入盘中价）、B2（并发无互斥）、
B3（失败静默）、G1（复权表权威性）、G3（锁无时点证明）等。

---

## v2.x ｜ 2026-10 之前

- 账户口径从「用户录入持仓」改为**理论账户**（本金 1/10/100 万，所有人一致）。
- 移除云端持仓同步（Supabase 仅保留调度功能）。
- 修复时区问题：所有时间改为北京时间并标注。
- 修复缺失行情时误用成本价导致盈亏假 0%。
- 引入历史锁定（`history_baseline.json`），回测不再每次重算。## v6.2 ｜ 2026-10-31 ｜ 双源交叉校验与自动修补

EODHD 账号可用（凭据已改为环境变量注入，禁止写入文档；免费额度只返回近 13 个月）。

**新增第二源校验**：`crosscheck_eodhd.py` 每日比对「当前持仓 + 次年预览前 5 名」的月度收益，
偏差 >2% 判异常。

**首次运行即抓出真问题**

| 标的 | 偏差 | 处理 |
|---|---|---|
| MU / STX | 0.00% | 通过 |
| NEM | 1.96% | 通过（临界） |
| MPC | 3.16% | 用 EODHD 覆盖近 13 个月并重接历史 |
| **SNDK** | **142.75%** | 已修补（SNDK 为 2025 年 WDC 分拆，本地序列不连续） |

修补后复验：5 只全部 0.00% 偏差。

**三源拼接最终形态**

| 层 | 来源 | 覆盖 |
|---|---|---|
| 历史 | Alpha Vantage 复权月线（每日 +22 只回填） | 5 → 目标 869 |
| 基础 | 新浪月线 + 本地公司行动修复 | 840 只 |
| 近 13 月 | EODHD 交叉校验并覆盖 | 持仓 + 预览候选，每日刷新 |

**当前数字**：持仓 MU/STX/NEM，预览 SNDK +385% / MU +210% / MPC +177%，全期 +2893%。

## v6.1 ｜ 2026-10-31 ｜ 拼接统一历史行情（不重拉）

用户要求「不全量重拉，只补全与修正」。做法：三层拼接。

| 层 | 来源 | 覆盖 | 作用 |
|---|---|---|---|
| 基础 | 现有新浪月线原始价 | 840 只，1999–2026 | 已有数据，不重拉 |
| 修复 | 本地公司行动识别（跳变≈拆股比例才中和） | 583 只被修复，2077 次动作 | 抹平拆股断点 |
| 权威 | Alpha Vantage 复权月线 | 5 只（每日 +22 回填） | 直接覆盖并校验本地修复 |

**产物**：static/prices_unified/*.json（840 只，连续性跳变 0.019%）+ manifest（来源分布、可疑清单）。

**效果（同一持仓、同一年）**
| 年 | 修复前 | 修复后 | 口径 A |
|---|---|---|---|
| 2013 | 23.17% | **33.54%** | 33.54% ✅ |
| 2024 | 23.57% | **104.94%** | 104.89% ✅ |
| 2021 | 17.26% | **73.62%** | 71.96% ✅ |

B 全期由 +2687% 修正为 **+2893%**，年化 23.67%；2013+ 区间 **+3021%**。
基线已显式提升（数据修正）。

**仍待**：Alpha Vantage 覆盖 5/869，每日回填 22 只；validate_prices.py 的覆盖率项在补齐前保持红。

## v6.0 ｜ 2026-10-31 ｜ 接入权威复权数据源（Alpha Vantage）

**背景**：第三方审计确认旧行情有拆股断点（NVDA 2021/2024、DUK 2012），导致 A/B 同持仓收益矛盾。

**已建成**
- 注册 Alpha Vantage 免费账号并验证通过：TIME_SERIES_MONTHLY_ADJUSTED 提供**拆股+分红复权**的月线，
  覆盖退市票，最早 1999 年。
- 验收全部通过：NVDA 2021 **+125.5%**（旧数据 -43.7%）、NVDA 2024 **+171.2%**（旧 -72.9%）、
  DUK 2012-07 **-2.02%**（旧 +193.9%）、AMCR 2026 **+18.8%**（旧 +468%）。
- 试算证明修复有效：仅换 5 只票，2024 年收益即由 23.57% 修正为 **104.94%**，与口径 A 的 104.89% 吻合。

**通道设计（历史异步）**
- fetch_prices.py：断点续传，每次补 22 只，产物 static/prices/<TICKER>.json 提交入库 → 可离线复现。
- .github/workflows/backfill-prices.yml：每天 03:10 UTC 自动回填 + 质量验收 + 提交。
- validate_prices.py：5 条验收（NVDA×2 / DUK / AMCR / 覆盖率 / 连续性）。
- **覆盖率闸门**：新源 <95% 时整体回退旧快照，避免新旧混算导致数字漂移；约 40 天后自动切换。

**待办**：在仓库 Secrets 添加 ALPHAVANTAGE_API_KEY（回填工作流需要）。

## v5.2 ｜ 2026-10-31 ｜ 第三轮整改（数据管线 P0）

- **Windows 编码崩溃**：variant_b / audit_b / freeze_* 在 cp936 下打印 emoji 会抛
  UnicodeEncodeError（冻结落后时 variant_b 直接崩溃、audit_b 全过却 rc=1）。统一改为 UTF-8 输出。
- **缺数据不再静默给错值**：year_perf 在无持仓或年末缺价时原来返回 -1.0 / 当作全年，
  现在抛错并终止，避免把 10 月价格当成 12 月。
- **preview.as_of 对齐数据**：原来写行情时间（10-31），实际用的是冻结月线（2026-10），改为写 2026-10。

**仍待处理（需数据源改造，已记入 KNOWN_ISSUES G10）**：
freeze_bars 在干净环境不可复现（631/840 只，退市票唯一来源是本地被忽略的 data/sina2）；
datafeed.load_bars 无 TTL，panel/cache 会压过 live，跨年结转取不到新月份；
拆股复权方向歧义导致的 A/B 同持仓收益矛盾。

## v5.1 ｜ 2026-10-31 ｜ 第二轮审查（数据工程/合规/SRE/测试架构）整改

**修复**
- **冬令时炸弹**：quotes.py 用固定 UTC-4，11-02 起与 equity.py（zoneinfo）每日分叉 → selftest 硬失败、收盘前后 70 分钟无法部署。改用 America/New_York。
- **部署失败无告警**：alert 从 
eeds: refresh 改为 
eeds: [refresh, deploy]，并覆盖 cancelled()。
- **新硬门禁 3 条**：当期收益必须由持仓权重独立复算（不再只与 stats 自证）、基线年份集合双向一致（删年即失败）、行情停更 >26h 直接失败（原来只警告）。门禁 82 → 85 项。

**承认的问题（未解决，需外部数据）**
- 拆股复权方向歧义：DUK 2012-07 +193.9%（真实≈0）、NVDA 2021/2024 -43.7%/-72.9%（真实 +125%/+171%），导致同一持仓 A/B 收益矛盾（2024：A +104.9% vs B +23.6%）。
- 行业表只有 2026 年快照（513/1209），2011 年 AIG+ZION 实际 66.7% 超过 60% 上限。
- 已尝试三种复权修法（因子阈值、方向感知、只用原始价），每种都会引入新的失真（如 CVC 收购跳变 +263%），因此**回滚到上一版并明确标注**。

**披露**
- 页面历史卡加「数据修复中 · 历史收益仅供参考」。
- KNOWN_ISSUES 新增 G10，记录四个缺陷、缓解措施与待办。

## v5.0 ｜ 2026-10-31 ｜ 历史回测只展示 2013 年起

数据审计确认 2010–2012 年行情覆盖仅 34%~50%、行业覆盖不足（KNOWN_ISSUES G5/G6），
因此**展示层统一裁剪到 2013 年起**：

| | 口径 B | 口径 A |
|---|---|---|
| 区间 | 2013–2025 · 13 年 | 同 |
| 累计 | +2725% | +4513% |
| 年化 | 29.3% | 34.3% |
| 最大回撤 | -40.3% | -23.2% |
| 胜率 | 13/13 | 13/13 |
| 同期标普 | +356% | +356% |

- 曲线从 2013 年归一为 1，累计/年化/回撤/胜率/基准全部按区间重算（不再显示全历史 summary）。
- 数据文件仍保留 2010 起，`SHOW_FROM` 单点控制，补齐数据后可直接放开。
- 一致性检查升级为「区间口径」校验（6 项），e2e 年份行数同步为 13。

## v4.9 ｜ 2026-10-31 ｜ 数据审计整改：伪拆股与幸存者偏差

第四路审计（独立重算）发现输入数据层缺陷，修复其中可离线修复的两项：

**伪拆股**：新浪日线对部分票已是拆股后价格，再乘一次因子会造出 +99%~+177% 的假月涨幅。
新增 _valid_splits()：用「原始价是否按比例下跌」校验拆股事件，不一致则跳过。
影响：2015 年 65.34% → 23.99%；2016/2019/2021 年选股随之改变。

**幸存者偏差**：行业表只覆盖 513/1209 只（只有 2026 年仍存续的票有分类），
旧实现把「行业未知」整体剔除 → 2010 年实际只有 34% 的池子参与排名。
改为「未分类」单独成桶、每年前 3 最多 1 只，不再整体剔除。

**异常过滤**：|ret12| > 500% 视为价格损坏（此前 PCL/GAS/HAR 有 4~5 位数假涨幅）。

**结果变化（口径 B）**

| 指标 | 修复前 | 修复后 |
|---|---|---|
| 累计 | +7088% | **+2687%** |
| 年化 | 30.63% | **23.12%** |
| 最深回撤 | -37.9% | **-43.2%** |
| 2026 持仓 | WDC/MU/WBD | **MU/STX/WBD** |

基线已用 BASELINE_UPDATE=1 显式提升（数据修正，非静默漂移）。
**仍存在的限制**：2010–2012 年行情覆盖 34%~50%、行业覆盖 41%、个别历史拼接（PLD）与代码变更结转，
详见 docs/KNOWN_ISSUES.md G5–G8。在这些限制消除前，B 的历史收益应视为**区间估计**而非精确业绩。


