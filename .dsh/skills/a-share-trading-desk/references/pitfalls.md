# 数据源细节与已知坑

每一条都是实际踩过、修过的问题。**遇到异常时先在这里找，不要重新排查。**

## 一、数据层（`data_sources.py`）

| 用途 | 源 | 说明 |
|---|---|---|
| 全市场列表 | 新浪 | 约 5,220 只；`mktcap`/`nmc` 单位是**万元**，要 ×1e4 |
| 前复权日线 | 腾讯 | `qfq`，成交量单位是**手** → `amount = volume × 100 × close` |
| 实时报价 | 腾讯 | `quote(codes)`，返回 `px/pct/high/low` |
| 指数 | 腾讯 | **必须传 `index=True`**，见坑 #4 |

**所有请求都 `Session.trust_env=False`（直连，不走代理）。**
只有东财 F10（基本面）需要代理。

## 二、踩过的坑

### #1 腾讯 K 线接口 501

`web.ifzq.gtimg.cn` 被高频调用后返回 **501**。
**解法**：优先 `proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get`，
失败再退回 `web.ifzq.gtimg.cn`，并加 `time.sleep(0.03)`。

### #2 日线滞后一天（**最容易漏，会算错趋势分**）

腾讯/新浪的日线在收盘后一段时间**仍停留在前一交易日**。
后果：当天刚创出的新高被漏掉，趋势模板、MA20、买区全部基于旧数据。

**解法**：`screen_v3.py` 的 `kline()` 里，若日线最后日期 < 今天，就用**实时价补一根当日 bar**：

```python
bar = {"date": today, "open": px, "close": px,
       "high": max(high, px), "low": min(low, px), "volume": nan}
```

修好后候选数从 1 只变 2 只——**说明这个坑确实在吞标的**。

### #3 东财 F10 限流返回空 → 被当成"无数据放行"

原逻辑把 `yoy_net` 为 NaN 当成"缺数据，放行"，导致**6 只没有财务数据的票**（银行、电力等）
混进候选池，还都显示"基本面分 0.0"。

**解法**：
1. `f10_growth()` 加 **3 次重试 + 退避**（0.8s/1.6s/2.4s）
2. 硬门槛改为 **`has_data & (yoy_net ≥ 20) & (yoy_rev ≥ 10)`** —— 无数据**直接剔除**
3. 日志单独打印"另 N 只无财务数据，已剔除"

修好后候选从 8 只缩到 2 只。

### #4 `quote(["000001"])` 返回平安银行

`000001` 既是上证指数代码，也是平安银行代码。默认返回个股。

**解法**：`ds.quote(["000001"], index=True)`。指数映射表 `INDEX_SYMBOLS`：
`000001`→`sh000001`、`399001`→`sz399001`、`399006`→`sz399006`。

### #5 新浪未复权数据把回测吹成 +620%

用新浪原始价做长期回测，除权缺口被当成下跌，收益虚高。
**解法**：回测一律用 `ds.kline_qfq()`（腾讯前复权）。修正后真实值 **+193.8%**。

### #6 腾讯 `web.ifzq` 并发被限

串行拉 400 只时偶发整批失败。
**解法**：控制并发（`time.sleep`），并接受"单只取不到就跳过"——**不要因为一只票失败而中断整轮**。

### #7 `run.cmd` 返回 exit code 1 但实际成功

`cli_prefs.json` 权限写入失败导致退出码非零，**报告照常生成**。
判断成功与否看 `data/logs/reports/` 下是否出现新目录 + `complete_report.md`。

### #8 面板"今日盈亏"与实际不符

`lib/data.js` 用缓存价算当日涨跌，缓存未更新当日 K 线时会显示 0 或旧值。
**解法**：收盘后手动把当日收盘补进 `data/cache/<TICKER>-YFin-data.csv`
（`Date/Open/High/Low/Close/Volume` 六列，日期格式 `YYYY-MM-DD 00:00:00+08:00`）。

### #9 yfinance 给 A 股返回自相矛盾的 K 线（TradingAgents 侧）

**现象**：2026-11-18 的 `002415.SZ` 从 yfinance 拿到
`Open 33.75 / High 35.59 / Low 35.08 / Close 35.29` —— **开盘价低于当日最低价**，
物理上不可能（33.75 恰好等于 11-13 的开盘价，像是索引错位）。
LLM 尽调报告直接指出这点，并把当天的形态与量能信息作废。

**根因**：`data_vendors["core_stock_apis"]` 原来是 `yfinance`，A 股 OHLCV 也走雅虎。

**修法（已落地）**：
1. `default_config.py` → `core_stock_apis = "eastmoney,yfinance"`。
   东财对非 A 股会抛 `NoMarketDataError`，美股仍自动回退雅虎（已验证 AAPL 正常）。
2. `yahoo/ohlcv.py` 加 `_repair_impossible_bars()`：Open/Close 超出 [Low, High] 时
   夹进区间并打 warning（兜底，防止美股将来出现同类问题）。
3. 清掉缓存里被污染的 11-18 行。

**注意**：`get_indicators` 只有 `alpha_vantage` / `yfinance` 两家，**没有东财**，
所以技术指标仍走雅虎。但多数指标只用 Close/High/Low/Volume，**不用 Open**，
影响仅限形态/跳空类判断。

### #10 尽调报"无可用数据"——**先查符号形态，别急着怪接口**（2026-11-30 一整天栽在这里）

**现象**：`diligence.py --tickers 600885,002415` 连跑 5 次，全部"该区间没有任何可用行"，
评级给出 **Hold / Underweight / Sell**（同一只票两次跑出相反结论）。报告里写着
"`600885` 为不带交易所后缀的代码形式……可能是代码映射错误/标的未覆盖"——
**分析师其实已经把病因说出来了，我们却当成数据源故障排查了一上午**。

**真正的根因（按因果顺序，不是并列）**：

1. `--tickers 600885` 传的是**裸 6 位码**，而 `eastmoney/client.py` 的 `is_cn_symbol()`
   当时只认带 `.SS` / `.SZ` 后缀的写法 → 东财直接抛
   `NoMarketDataError("Eastmoney covers A-shares only")`；
2. 路由于是回落到 yfinance → 雅虎对 A 股返回 **429** 或 `YFTzMissingError`；
3. 真实报错因此**总是显示成雅虎限流**。`get_stock_data` 手动验证"正常"，是因为我手动敲的是
   `600885.SS` —— **这个对照把病因掩盖了一整天**。

**次要问题（真实存在，但不是本次主因）**：`technical_indicators` 只有 `yfinance` 一家，
即使符号写对，指标也仍是单点；东财限流时返回 `data: null`（HTTP 200）又被读成"该区间无 K 线"，
进一步让分析师断言"标的未被覆盖"。

**修法（全部已落地）**：

1. `is_cn_symbol()` **接受裸 6 位码**，`to_secid()` / `secucode()` 按前缀推断交易所
   （6→SH、0/3→SZ、4/8→BJ）；带后缀的老写法行为不变；
2. 新增 `vendors/eastmoney/indicators.py`：用东财 OHLCV **本地计算** 13 个指标
   （`close_50_sma` / `close_200_sma` / `close_10_ema` / `macd` / `macds` / `macdh` / `rsi` /
   `boll` / `boll_ub` / `boll_lb` / `atr` / `vwma` / `mfi`），RSI/ATR 用 Wilder 平滑对齐 stockstats；
   `router.py` 映射加 `eastmoney`，`default_config.py` 改 `technical_indicators = "eastmoney,yfinance"`；
3. `client.kline()` 对空 payload **重试 3 次**，仍空抛 `VendorUnavailableError`
   （＝供应商故障，不代表标的有问题）；只有格式正常而 klines 为空才算真无数据（返回 `[]`）；
4. `vendors/yahoo/snapshot.py` 的 `_verified_rows()` 对 A 股改走东财 —— 它原来只走
   `load_ohlcv`（＝雅虎），所以"**确定性核验快照**"对 A 股永远返回 `NO_DATA_AVAILABLE`，
   分析师只能在报告里写"精确数值无法交叉校验"；
5. 回归测试：`tests/test_eastmoney_indicators.py`（13 指标 + 数学恒等式）、
   `tests/test_eastmoney_client.py`（裸码解析、限流归类、重试、空区间）。

**判读纪律（记住这条，比记接口更重要）**：

- 报告里凡出现"无法定价 / 数据不可用 / 不设价位"，该轮评级**一律按「未覆盖」处理**，不得作为买卖依据；
- 排查顺序改成：**① 符号形态（有无后缀）→ ② 单只能不能拉 → ③ 接口是不是限流 → ④ 财务**，
  别一上来就怀疑数据源；
- 手动验证必须**用和流水线完全一样的入参**（裸码就测裸码），否则验的是另一个问题。

**已知边界**：当日 bar 没成形时（盘前/盘中早段），任何源都算不出"今天"的指标值 —— 物理限制，不是故障。

## 三、排错顺序

数据不对时按这个顺序查，别跳步：

```
1. 单只票能不能拉？（data_sources.quote(["600111"])）
   ├ 不能 → 网络/接口 → 换备用接口，直连不要走代理
   └ 能   → 下一步
2. 日线最后日期是今天吗？
   ├ 否 → 坑 #2，补当日 bar
   └ 是 → 下一步
3. 财务数据拿到了吗？（f10_growth）
   ├ 空 → 坑 #3，重试；仍空则该票本轮剔除
   └ 有 → 下一步
4. 板块过滤生效吗？（有没有 300/301/688/689）
   └ 有 → 报警，检查 stage0 的 assert
```

## 四、回测基线（改动策略后要对比的基准）

| 指标 | 值 |
|---|---|
| 区间 | 2024-03 → 2026-11 |
| 交易数 | 206 |
| 胜率 | 41.3% |
| 平均收益 | +3.94% |
| 盈亏比 PF | 1.92 |
| 累计收益 | +193.8% |
| 最大回撤 | −15.5% |
| 同期基准 | +153.8% |

**基本面分层（有前视偏差，仅作方向参考）**：
`yoy_net ≥ +20%` 组 胜率 43.7% / +4.92% / PF 2.18 —— 门槛是有效的。

**迭代纪律**：改动必须在同窗口回测上取得 **≥10% 的改善**才采纳；
评估节点为 20 笔成交 / 一个季度 / 连续 5 笔亏损。
详见 `research/策略迭代日志.md`。

## 五、LLM 通道

当前走三个通道之一，配置在 `.env`：

| 通道 | provider | 模型 | 备注 |
|---|---|---|---|
| 本地 Magpie 网关 | `magpie` | `opendesign/deepseek-v4.1-flash` | 默认，`http://127.0.0.1:3425/v1` |
| Open Design 云网关 | `open-design` | `deepseek-v4.1-flash` | 需 `OPENDESIGN_API_KEY` |
| DeepSeek 官方 | `deepseek` | `deepseek-flash` | 直连 |

**换模型只改 `.env` 三行**，代码不用动。
`deepseek-v4-pro` 更强但慢约 65%、token 少一半——适合关键决策前复核，不适合日常巡检。

## 六、盘前尽调（07:00）踩过的坑（2026-11-25）

| 症状 | 真因 | 处置 |
|---|---|---|
| `diligence.py` 跑 7 分钟后 `ok=false`，stderr 里是 `Polymarket search failed ... ConnectTimeout` | news 分析师的预测市场工具直连 Polymarket，国内网络不通，原来 30s 超时 ×N 把整轮拖死 | **已修（2026-11-25 晚）**：`polymarket.py` 改成 4s 快失败 + 进程内熔断（首个 topic 最多 ~8s，后续 0s），news 分析师**已恢复**（`--analysts market,news,fundamentals`）；消息面另有固化脚本 `tools/news_digest.py` |
| 探活两次都 `TimeoutError (20.0s)`，直接判「没有可用模型」 | 网关偶发 20s 抖动（实测同一时刻 `/v1/models` 与 `/chat/completions` 都正常，2s 返回） | `--no-probe` 跳过探活再跑一次；不要把一次探活超时当成网关挂了 |
| 分析成功但脚本崩：`ValueError: '...\.tradingagents\logs\600885.SS\2026-11-25' is not in the subpath of ...` | CLI 默认把报告写 `~/.tradingagents/logs`，脚本硬 `relative_to(ROOT)` | 已修：脚本默认 `TRADINGAGENTS_RESULTS_DIR=<repo>/data/logs/reports`，且 `_rel()` 兼容仓库外路径；历史报告可手工拷进 `data/logs/reports/<TICKER>_<日期>_<时间>` |
| 尽调还没跑完就先把「等回踩买入」推去飞书，结果几分钟后被 Underweight 打脸 | 流程顺序错：结论要等尽调回来再写/再推 | **先把尽调跑完拿到评级，再写 PORTFOLIO.md、再重建面板、再推送**；已推错的要补一条「更正」 |

## 七、上游 TradingAgents 已转 TypeScript：**不要整库 merge**

2026-11-27 核查（`git fetch https://github.com/TauricResearch/TradingAgents.git main`）：

| 项 | 上游现状 |
|---|---|
| 最新提交 | `121265d release: TradingAgents 1.0.1` |
| 顶层结构 | `src/`、`package.json`、`tsconfig*.json`、`biome.json` —— **TypeScript 重写** |
| 关键事实 | **`tradingagents/`（Python 包）已从上游删除**（`git ls-tree FETCH_HEAD:tradingagents` → not a valid object） |
| 与本地关系 | 本地 0.7.1 + 16 个本地提交；上游在 v0.7.1 之后只有 3 个提交，全是 1.0/TS 线 |

**结论**：所谓「更新 TradingAgents」在本仓库里**等于换技术栈**，不是升级。整库 merge 会删掉：

- `tradingagents/` 全部 Python 代码（我们所有脚本 import 的依赖）；
- 我们对 `polymarket.py`（快失败 + 熔断）、`diligence.py`（报告目录）的补丁；
- `.env` 里的 Magpie 网关配置（`TRADINGAGENTS_LLM_PROVIDER=magpie`）与 A 股 vendor（东财/腾讯/新浪）——**上游没有这些**。

**该怎么做**：
1. **本仓库保持 0.7.1 + 本地补丁**，依赖只做 patch/minor 升级，升级后必须跑 smoke：`import tradingagents` + `tradingagents --help` + `diligence.py --help` + 一次 `ds.quote()`；
2. 想用 1.0 的 TS 版 → **另开独立目录并行**（Node 环境、重接 LLM 网关与 A 股数据源），不要把两套塞进一个仓库；
3. 版本快照见仓库根 `requirements.lock`（`pip freeze`，92 个包），回滚时据此对齐。

## 八、2026-12-08：「缺数据」的三条根因与修法（**别再每天缺**）

12-08 一天之内，日报里同时出现「全市场池 5,223→2,283」「三张报表 NO_DATA_AVAILABLE」「Eastmoney 连接中断」「五只个股公告未检索到」。逐条查完，**没有一条是市场没数据**，全是链路问题：

| # | 症状 | 真因 | 修法（已落地） |
|---|---|---|---|
| 1 | 尽调报告「利润表/资产负债表/现金流量表全部 NO_DATA_AVAILABLE」 | **东财 vendor 根本没实现这三个方法**。`fundamental_data` 配的是 `eastmoney,sec_edgar,yfinance`，router 只保留 `VENDOR_METHODS[method]` 里存在的 vendor → A 股实际落到 SEC EDGAR + 雅虎，雅虎对 `.SS/.SZ` 什么都没有。**每天缺、缺了很久** | 新增 `vendors/eastmoney/statements.py`（`get_balance_sheet` / `get_income_statement` / `get_cashflow`），按 **G 一般 / B 银行 / I 保险** 三套模板自动选，`router.py` 注册；`tests/test_eastmoney_statements.py` 8 条回归 |
| 2 | 「Eastmoney 连接中断」→ `get_fundamentals` 整个挂 | `push2.eastmoney.com`（实时行情）从本机**常年连不上**（`RemoteDisconnected`），而 `get_fundamentals` 把它当必需项 | `client.quote()` 失败时改用**历史线最后一根 + 最新报告**推算（标记 `_derived`，PE/PB 标静态口径）；`get_fundamentals` 对行情/资金流分别降级，**报告主体照常输出** |
| 3 | 日线整段消失 / 指标全 N/A | `push2his` 连续请求会被直接掐连接（`RemoteDisconnected`） | `client._get` 加**全局节流 0.35s + 重试 + 备用主机**（`82.push2his` / `datacenter-web`）；仍失败则 **腾讯前复权日线兜底**，每根 bar 带 `source` 字段 |
| 4 | 全市场池 5,223 → 2,283（重跑只剩 899），**无任何报错** | `data_sources.universe()` 任何一页失败就 `break`，后面所有页直接消失 | 改为**逐页重试 3 次 → 失败记页码并继续翻 → 池子 <4,500 整体重拉**，并把 `UNIVERSE_STATS`（失败页/是否完整）暴露给调用方 |
| 5 | 「近 30 天无券商研报」 | `research_digest.fetch_reports()` 把**接口异常**和**真的没有研报**都返回 `[]`，摘要里长得一模一样 | 失败返回 `None`，摘要写「⚠️ 研报接口失败，未取到数据（不能判定为无研报）」 |
| 6 | 消息面/研报摘要只有 3 只持仓，**候选 601918 / 603317 完全没覆盖** | 两个 digest 只从 `PORTFOLIO.md` 两节表格取代码，当日定池的新候选还没写进去 | 新增 `tools/desk_symbols.py`：持仓 + 候选池 + **当日 `screen_today_*.json` 的过门槛/7-8 名单**，并标注每只的来源 |
| 7 | 尽调报告「行情与估值数据全部缺失 / 无法定价」 | 12-08 那一轮 `--analysts news,fundamentals`，**没跑 market 分析师** | 尽调默认口径是 `market,news,fundamentals`；缺 market 就等于没有价格，报告必然写「无法定价」 |

**判读纪律（补充）**：
- 「数据不可用 / 接口失败」与「没有这条数据」是**两件事**，任何脚本都不许把前者写成后者；
- 任何全市场统计（池子大小、漏斗各层）**必须带完整性标记**，不完整就明说会漏选，不许照常出结论；
- 修完必须**当场验证**：12-08 已验证 5 只标的 × 4 个工具（银行 601398、保险 601318 走 B/I 模板）全部返回真实报表。

