# A股 ETF 盘中 MACD 做T & 国家队(中央汇金)监控看板

面向 **20万资金 · 万0.5 · 免5** A 股 ETF 实战交易者的精简版工作台。

## 核心功能（v2.5）

1. **Neon AI 每日波段交易指引 + 本机 2 秒级执行监视器（大脑研判 × 毫秒执行闭环）**
   - 每天盘后 `15:35`、盘前 `09:05`、盘中 `10:15 / 14:15`（周一至周五），云端 AI 拉取客观全市场/波段 RS/汇金/重仓资金数据并联网检索隔夜外盘与政策催化，输出清晰的次日波段指引与机器可执行的 `config/daily_plan.json` 并自动推送到仓库。
   - 你本机的 Web 看板与 Windows 桌面悬浮窗每 3 分钟自动（或点击「🔄 同步最新AI指引」）通过 `git fetch + git show` 无冲突拉取最新指引，**每 2 秒实时逐条核对价位区间、VWAP、5m/15m MACD、重仓主力资金流与 IOPV 护栏**；一旦全部满足，立刻以最高优先级响铃、弹窗并闪烁悬浮窗与角落小圆点，同时在 K 线主图画出「AI防守线 / AI目标位」参考虚线。
   - [`market_pack.py`](src/etf_t/analysis/market_pack.py) 升级波段核心客观指标：沪深两市总成交额、中证1000 vs 上证50风格剪刀差、行业 ETF 5日/20日相对沪深300超额 RS、MA20 乖离率（防追高）、周线+日线共振、日线 ATR14%。
2. **Windows 10/11 桌面置顶悬浮监控窗（完整保留 Web 端，共用同一后台与提醒日志）**
   - 极简暗色无边框置顶小窗，纵向同屏展示所有持仓与自选 ETF：**代码简称 + 现价/红绿涨跌幅 + 实时做T卖出位(反T高抛) & 做T买入位(低吸/接回) + AI指引/实时触发信号**。
   - **双击任意位置瞬间隐藏**为屏幕角落极低调的半透明小圆点（可拖动，触发 AI 指引或做T信号时小圆点会闪烁提示，**再双击小圆点即刻还原**）；顶栏支持一键「同步AI」、调透明度与 `2s / 5s / 15s` 刷新频率。
   - 内置纯离线波形合成提示音（新增 AI 指引专属四音提示音 `plan_buy / plan_sell / plan_stop`，Windows 原生 `winsound` 异步播放），同步写入 `archive/alerts/`。
   - Windows 可直接双击根目录 `start_desktop_float.bat`（自动静默拉起内置 Web 后台 + 桌面悬浮窗，零黑框），或命令行运行 `PYTHONPATH=src python scripts/run_float.py`。
   - Web 顶栏同步附带 Chrome/Edge 一键「悬浮小窗」（画中画）按钮。
3. **MACD 盘中做T（v2.4 双周期共振升级）+ 声音提醒 + 双引擎资金流向穿透台（支持 `2秒 / 5秒 / 15秒` 实时刷新）**
   - 实时 `1分 / 5分 / 15分 / 日线` 联动 K 线 + 分时均线 `VWAP` + `BOLL(20,2)` + 底部经典 `MACD(12,26,9)`，内嵌「中央汇金持仓 × 风险偏好气候」日趋势联合研判条。
   - **v2.4 实盘回测改进版做T规则（零未来函数，32只ETF 41日盲测验证）**：摒弃易卖飞/接飞刀的逆势极值猜顶抄底，升级为 **「15m大周期定方向 + VWAP分水岭 + 5m MACD顺势金死叉」**，配合 **持仓≥10m浮盈抽脚止盈 + `2.5×ATR`防卖飞动态止损 + `14:15`后只平不开**，反T净胜率由 `44.2% → 67.7%`（`159558` 由 `51.2% → 72.7%`）。支持随时运行 `scripts/backtest_intraday_t.py` 复现与跟踪回测。
   - **做T时机声音提醒（Web Audio 离线合成）**：高抛下行三音 / 低吸上行三音 / 折溢价双脉冲音 / AI指引四音，严格受 T+1 持仓约束（空仓与 T+1 锁定绝不响卖出音），自动去重并落盘 `archive/alerts/{date}.jsonl`。
   - **双引擎资金流向监控**：实时 `IOPV` 折溢价 + 5 档委比 + 前 10 大重仓股 Level-2 主力资金穿透（新浪限流自动无缝切换腾讯重仓主动买卖差），国内行情接口默认直连绕过本机代理。
4. **国家队（中央汇金）总仓位占比变化（近20日 / 近1年 / 近2年）& A股风险偏好气候 & 五维雷达**
   - 保留 2025 年报（§9.2）基准对比柱状图、7 大宽基占总仓位明细表与五维雷达；历史图支持 **`近20日 | 近1年 | 近2年`** 切换并叠加右轴 **沪深300ETF (`510300`)**；自动提炼「汇金持仓 × 风险偏好气候」并联动至全站日趋势判断。
5. **每日数据存档与持续复盘改进中心（Web 第4个标签页 + 自动归档）**
   - 一键归档每日汇金仓位与雷达、双引擎资金流、5 分钟 K 线 `.csv.gz`、盘中提醒记录、滚动份额库与 AI 每日指引 (`archive/plans/`)，支持历史日期回溯、复盘改进日志与一键导出 JSON。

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

# 3A. 启动 Windows 桌面悬浮窗 + 自动拉起 Web 看板（推荐！Windows 也可直接双击 start_desktop_float.bat）
PYTHONPATH=src python scripts/run_float.py --host 127.0.0.1 --port 8050

# 3B. 仅启动 Web 监控看板（启动后在浏览器打开 http://127.0.0.1:8050）
PYTHONPATH=src python scripts/run_web.py --host 127.0.0.1 --port 8050

# 4. 运行日内做T策略回测（对比改进前 v2.3.1 vs 改进后 v2.4.0，次根开盘成交+万0.5免5+滑点）
PYTHONPATH=src python scripts/backtest_intraday_t.py --code 159558 --show-trades
PYTHONPATH=src python scripts/backtest_intraday_t.py --all

# 5. 手动拉取每日客观复盘数据包（供盘前/盘后复盘）
PYTHONPATH=src python scripts/fetch_review_pack.py --fast

# 6. 手动执行盘后全量客观数据归档（或直接在 Web「历史存档与复盘」页点击归档）
PYTHONPATH=src python scripts/record_daily.py
```

## 目录结构（精简版）

```text
├── start_desktop_float.bat            # Windows 双击无黑框一键启动桌面悬浮窗 + Web 后台
├── config/portfolio.json              # 真实持仓、可用现金与自选配置
├── archive/                           # 每日全量客观存档与复盘沉淀
│   ├── shares/                        # 2年周频+滚动日频官方份额历史 (etf_shares_history.csv)
│   ├── national_team/                 # 每日汇金总仓位、风险偏好气候与五维雷达快照 (.json)
│   ├── capital_flow/                  # 每日持仓/自选ETF双引擎资金穿透与10日复盘 (.json)
│   ├── intraday_5m/                   # 每日5分钟K线压缩存档 (.csv.gz)
│   ├── alerts/                        # 每日盘中做T声音提醒触发记录 (.jsonl)
│   └── review_notes/                  # 每日复盘与策略改进日志 (.json)
├── scripts/
│   ├── run_float.py                   # 启动 Windows/跨平台桌面置顶悬浮窗（自动保活 Web 后台）
│   ├── run_web.py                     # 启动 Web 看板
│   ├── backtest_intraday_t.py         # 日内做T策略零未来函数回测工具（支持单标的与全库样本外验证）
│   ├── fetch_review_pack.py           # 每日盘前/盘后客观数据包采集
│   ├── record_daily.py                # 盘后全量客观数据归档
│   └── seed_huijin_2y_shares.py       # 一次性回补2年上交所+深交所官方份额基线
├── src/etf_t/
│   ├── config.py                      # 账户口径、16只国家队监控宽基、前十大龙头股映射
│   ├── data/                          # 多源直连行情抓取 (fetcher)、持仓管理 (portfolio)、归档 (recorder)
│   ├── analysis/                      # v2.4 双周期共振 MACD 做T (macd_t)、双引擎资金流 (capital_flow)、国家队2Y与风偏气候 (national_team)
│   ├── desktop/                       # Windows 桌面置顶悬浮窗 (float_widget) 与离线 WAV 提示音引擎 (sound)
│   └── web/                           # FastAPI 后端、本地化 ECharts 与四页签看盘复盘台
└── tests/                             # MACD 持仓约束与防卖飞止损、桌面悬浮点位/音频、国家队风偏与 Web/归档 API 测试
```
