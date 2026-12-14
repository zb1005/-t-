# A股 ETF 盘中 MACD 做T & 国家队(中央汇金)监控看板

面向 **20万资金 · 万0.5 · 免5** A 股 ETF 实战交易者的精简版工作台。

## 核心功能

1. **MACD 盘中做T看盘台**
   - 实时 `1分 / 5分 / 15分 / 日线` 联动 K 线 + 分时均线 `VWAP` + `BOLL(20,2)` + 底部经典 `MACD(12,26,9)`。
   - 严格绑定 `config/portfolio.json` 中的真实持仓股数、可卖份额与可用现金（默认预置 `159558 半导体设备ETF易方达` 全仓，可在页面随时编辑），彻底杜绝无底仓卖点。
   - 内置开盘 30 分钟趋势日保护、黄金做 T 时间窗、`IOPV` 折溢价警戒、重仓龙头股实时温度与 **万0.5 免5 做T收益/摊低成本速算器**。
2. **国家队（中央汇金）五维动向雷达**
   - 监控 15 只中央汇金重仓宽基 ETF + 1 只非汇金对照组（`588080` vs `588000`）。
   - 综合成交放量倍数、尾盘 30m/末 5m 突袭占比、同指数对照差值、上交所官方份额（严格标注已确认日期）与中金所「中信期货」席位净空头变动。
3. **每日盘前 / 盘后客观数据包 & 自动归档**
   - `scripts/fetch_review_pack.py` 一键输出全市场客观数据，供盘前/盘后综合复盘（不做机械打分）。
   - GitHub Actions 每个交易日收盘后自动归档国家队快照、ETF 官方份额与 5m K 线至 `archive/`。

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

# 5. 手动执行盘后客观数据归档
PYTHONPATH=src python scripts/record_daily.py
```

## 目录结构（精简版）

```text
├── config/portfolio.json              # 真实持仓、可用现金与自选配置
├── archive/                           # 每日客观数据归档（份额 / 国家队快照 / 5m K线）
├── scripts/
│   ├── run_web.py                     # 启动 Web 看板
│   ├── fetch_review_pack.py           # 每日盘前/盘后客观数据包采集
│   └── record_daily.py                # 盘后客观数据归档
├── src/etf_t/
│   ├── config.py                      # 账户口径、16只国家队监控宽基、龙头股映射
│   ├── data/                          # 多源行情抓取 (fetcher)、持仓管理 (portfolio)、归档 (recorder)
│   ├── analysis/                      # 经典 MACD 做T (macd_t)、国家队五维雷达 (national_team)、客观扫描 (market_pack)
│   └── web/                           # FastAPI 后端与精简版单页看盘台
└── tests/                             # MACD 持仓约束、国家队五维与 Web API 测试
```
