"""Core configuration for the A-share T+1 ETF trading & backtesting system."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
DAILY_DIR = DATA_DIR / "daily"
INTRADAY_DIR = DATA_DIR / "intraday"
SHARES_DIR = DATA_DIR / "shares"
REPORTS_DIR = DATA_DIR / "reports"

for _d in (DATA_DIR, DAILY_DIR, INTRADAY_DIR, SHARES_DIR, REPORTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class AccountConfig:
    """User account parameters tailored to 200k RMB, 0.5 bps commission, min_fee=0 (免5)."""

    initial_capital: float = 200_000.0
    commission_rate: float = 0.00005  # 万0.5 (0.005%)
    min_commission: float = 0.0       # 免5
    stamp_duty_rate: float = 0.0      # A股ETF免印花税
    transfer_fee_rate: float = 0.0    # A股ETF免过户费
    lot_size: int = 100               # 1手 = 100份
    default_slippage_bps: float = 5.0 # 单边默认滑点 5 bps (0.05%)，日内T会做 0/5/10/15 bps 压力测试
    max_single_etf_weight: float = 0.35
    max_positions: int = 4

    # Three-bucket allocation within active portfolio / target ETF
    core_ratio: float = 0.55          # 核心底仓（吃主升段）
    swing_ratio: float = 0.25         # 波段T仓位
    intraday_cash_ratio: float = 0.20 # 日内T机动现金比例


@dataclass(frozen=True)
class ETFMeta:
    """Metadata for a representative high-liquidity A-share T+1 ETF."""

    code: str
    name: str
    category: str          # 宽基 / 科技成长 / 金融周期 / 防御红利 / 消费医药
    index_name: str
    exchange: str          # sh / sz
    leaders: List[str] = field(default_factory=list)  # Top constituent leader stock codes (for Lead-Lag)
    intraday_suitable: bool = True                    # High enough volatility & liquidity for Intraday T


# Curated deduplicated A-share T+1 ETF universe (one liquid leader per index/theme)
DEFAULT_ETF_UNIVERSE: List[ETFMeta] = [
    # Broad-based indices
    ETFMeta("510300", "沪深300ETF", "宽基", "沪深300", "sh", ["600519", "300750", "601318"], True),
    ETFMeta("510500", "中证500ETF", "宽基", "中证500", "sh", ["002371", "300308", "600418"], True),
    ETFMeta("512100", "中证1000ETF", "宽基", "中证1000", "sh", ["300476", "002463", "688041"], True),
    ETFMeta("159915", "创业板ETF", "宽基", "创业板指", "sz", ["300750", "300059", "300760"], True),
    ETFMeta("588000", "科创50ETF", "宽基", "科创50", "sh", ["688981", "688041", "688012"], True),
    # High-beta sectors / main uptrend & T candidates
    ETFMeta("512480", "半导体ETF", "科技成长", "中证全指半导体", "sh", ["688981", "002371", "688041"], True),
    ETFMeta("515050", "5G通信ETF", "科技成长", "中证5G通信", "sh", ["300308", "300502", "002475"], True),
    ETFMeta("159819", "人工智能ETF", "科技成长", "中证人工智能", "sz", ["300308", "688041", "002230"], True),
    ETFMeta("512980", "传媒ETF", "科技成长", "中证传媒", "sh", ["002027", "300418", "300058"], True),
    ETFMeta("512880", "证券ETF", "金融周期", "中证全指证券", "sh", ["300059", "600030", "601688"], True),
    ETFMeta("512660", "军工ETF", "科技成长", "中证军工", "sh", ["600760", "600893", "002179"], True),
    ETFMeta("515790", "光伏ETF", "科技成长", "中证光伏产业", "sh", ["300274", "601012", "600438"], True),
    ETFMeta("515030", "新能源车ETF", "科技成长", "中证新能源车", "sh", ["300750", "002594", "300124"], True),
    ETFMeta("512400", "有色金属ETF", "金融周期", "中证申万有色", "sh", ["601899", "603993", "601600"], True),
    ETFMeta("512010", "医药ETF", "消费医药", "沪深300医药", "sh", ["600276", "300760", "603259"], True),
    ETFMeta("512690", "酒ETF", "消费医药", "中证酒", "sh", ["600519", "000858", "000568"], True),
    # Defensive / low-vol (suited for swing & uptrend rotation, less for high-freq intraday T)
    ETFMeta("510880", "红利ETF", "防御红利", "上证红利", "sh", ["601088", "601919", "601288"], False),
    ETFMeta("512800", "银行ETF", "防御红利", "中证银行", "sh", ["600036", "601166", "601398"], False),
    ETFMeta("515220", "煤炭ETF", "金融周期", "中证煤炭", "sh", ["601088", "601225", "600188"], True),
    ETFMeta("512170", "医疗ETF", "消费医药", "中证医疗", "sh", ["300760", "300015", "603259"], True),
]

ETF_MAP: Dict[str, ETFMeta] = {item.code: item for item in DEFAULT_ETF_UNIVERSE}

DEFAULT_ACCOUNT = AccountConfig()
