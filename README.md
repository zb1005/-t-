# A股 ETF 盘中 MACD 做T & 国家队(中央汇金)监控看板

面向 **20万资金 · 万0.5 · 免5** A 股 ETF 实战交易者的精简版工作台。

## 核心功能（v2.2）

1. **MACD 盘中做T + 声音提醒 + 双引擎资金流向穿透台（支持 `2秒 / 5秒 / 15秒` 实时刷新）**
   - 实时 `1分 / 5分 / 15分 / 日线` 联动 K 线 + 分时均线 `VWAP` + `BOLL(20,2)` + 底部经典 `MACD(12,26,9)`。
   - **做T时机声音提醒（Web Audio 离线合成，无需音频文件）**：
     - 顶部内置 `🔔 提醒音:开/关` 开关与 `试听` 按钮，区分三类提示音：**高抛/诱多（下行三音）**、**低吸/接回（上行三音）**、**IOPV 折溢价≥0.35% / 单边上涨保护（双脉冲音）**。
     - 严格受真实 T+1 持仓约束（空仓与 T+1 锁定绝不响卖出音），内置 30 分钟同信号防刷屏去重，触发时同步弹出右下角 Toast 并自动落盘至 `archive/alerts/{date}.jsonl`。
   - **双引擎资金流向监控（破解 ETF 做市商统计失真）**：
     - **引擎 A**：实时 `IOPV` 折溢价率 + 内外盘主动买卖差 + 5 档买卖盘口与委比 OBI%。
     - **引擎 B**：并发实时穿透底层前 10 大核心重仓股的真实 Level-2 分级资金流（特大单 + 大单 = 主力净流入），自动诊断「真拉升」「诱多预警」「逆势吸筹（越跌越买）」「真砸盘」，并动态绘制 2s/5s 盘中双引擎曲线。
     - **引擎 C**：近 10 个交易日真实量价、份额变动与前十大重仓股主力资金复盘。
   - 严格绑定 `config/portfolio.json` 中的真实持仓股数、可卖份额与可用现金（默认预置 `159558 半导体设备ETF易方达` 全仓），内置万0.5免5做T速算器。
2. **国家队（中央汇金）总仓位占比变化（近20日 / 近1年 / 近2年）& 五维雷达**
   - 保留 2025 年报（§9.2）基准对比柱状图、7 大宽基占总仓位明细表与五维异动雷达。
   - 在历史曲线图上新增 **`近20日 | 近1年 | 近2年`** 切换（上交所 2 年真实官方周频/日频份额 + 深交所定期报告季度官方份额插值），**左轴汇金纯份额总仓位水位%，右轴叠加沪深300ETF (`510300`) 走势**，支持切换「总仓位水位+沪深300」与「7 大宽基占总仓位堆叠演变」双视角。
3. **每日数据存档与持续复盘改进中心（Web 第4个标签页 + 自动归档）**
   - Web 内置「历史存档与复盘」面板：支持**一键归档今日全量数据**（汇金仓位与雷达快照、双引擎资金流快照、5 分钟 K 线 `.csv.gz`、盘中提醒记录、滚动份额库）、按日期回溯每日数据、编写并保存结构化「每日复盘与改进日志」（存入 `archive/review_notes/{date}.json`），以及一键导出当日完整 JSON。
   - `scripts/fetch_review_pack.py` 一键输出全市场客观数据，供盘前/盘后综合复盘（不做机械打分）。
   - GitHub Actions 每个交易日收盘后自动运行 `scripts/record_daily.py` 归档至 `archive/`。

## 本地拉取与运行指令

```bash
# 1. 拉取（或更新）仓库（建议指定目录名 etf-t，避免仓库名 -t- 连字符导致 cd 不便）
git clone https://github.com/zb1005/-t-.git etf-t
cd etf-t
# 若之前已克隆过：
# git pull --rebase origin main

# 2. 创建虚拟环境并安装依赖
python3 -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 3. 启动 Web 监控看板（启动后在浏览器打开 http://127.0.0.1:8050）
PYTHONPATH=src python scripts/run_web.py --host 127.0.0.1 --port 8050

# 4. 手动拉取每日客观复盘数据包（供盘前/盘后复盘）
PYTHONPATH=src python scripts/fetch_review_pack.py --fast

# 5. 手动执行盘后全量客观数据归档（或直接在 Web「历史存档与复盘」页点击归档）
PYTHONPATH=src python scripts/record_daily.py
```

## 目录结构（精简版）

```text
├── config/portfolio.json              # 真实持仓、可用现金与自选配置
├── archive/                           # 每日全量客观存档与复盘沉淀
│   ├── shares/                        # 2年周频+滚动日频官方份额历史 (etf_shares_history.csv)
│   ├── national_team/                 # 每日汇金总仓位与五维雷达快照 (.json)
│   ├── capital_flow/                  # 每日持仓/自选ETF双引擎资金穿透与10日复盘 (.json)
│   ├── intraday_5m/                   # 每日5分钟K线压缩存档 (.csv.gz)
│   ├── alerts/                        # 每日盘中做T声音提醒触发记录 (.jsonl)
│   └── review_notes/                  # 每日复盘与策略改进日志 (.json)
├── scripts/
│   ├── run_web.py                     # 启动 Web 看板
│   ├── fetch_review_pack.py           # 每日盘前/盘后客观数据包采集
│   ├── record_daily.py                # 盘后全量客观数据归档
│   └── seed_huijin_2y_shares.py       # 一次性回补2年上交所+深交所官方份额基线
├── src/etf_t/
│   ├── config.py                      # 账户口径、16只国家队监控宽基、前十大龙头股映射
│   ├── data/                          # 多源行情抓取 (fetcher)、持仓管理 (portfolio)、归档与复盘库 (recorder)
│   ├── analysis/                      # 经典 MACD 做T (macd_t)、双引擎资金流 (capital_flow)、国家队2Y仓位与雷达 (national_team)、客观扫描 (market_pack)
│   └── web/                           # FastAPI 后端与四页签看盘复盘台
└── tests/                             # MACD 持仓约束、国家队五维与 v2.2 Web/归档 API 测试
```
