"""Core configuration for the streamlined A-share ETF AI Review, National Team Tracker & MACD T Desk."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
DATA_DIR = PROJECT_ROOT / "data"
DAILY_DIR = DATA_DIR / "daily"
INTRADAY_DIR = DATA_DIR / "intraday"
SHARES_DIR = DATA_DIR / "shares"
CACHE_DIR = DATA_DIR / "cache"
ARCHIVE_DIR = PROJECT_ROOT / "archive"

for _d in (CONFIG_DIR, DATA_DIR, DAILY_DIR, INTRADAY_DIR, SHARES_DIR, CACHE_DIR, ARCHIVE_DIR):
    _d.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class AccountConfig:
    """User account profile: ¥200,000 capital, 万0.5 (0.005%) commission, 免5 (min_fee=0)."""

    initial_capital: float = 200_000.0
    commission_rate: float = 0.00005  # 万0.5
    min_commission: float = 0.0       # 免5
    stamp_duty_rate: float = 0.0      # ETF免印花税
    transfer_fee_rate: float = 0.0    # ETF免过户费
    lot_size: int = 100               # 1手 = 100份


DEFAULT_ACCOUNT = AccountConfig()


@dataclass(frozen=True)
class HuijinETFMeta:
    """Core wide-base ETFs heavily held by Central Huijin (2025 annual report baseline) + control ETFs."""

    code: str
    name: str
    group: str
    exchange: str          # sh / sz
    huijin_ratio_pct: float  # 2025年报国家队合计持仓占当时总份额比例 (%)
    is_control: bool = False  # True = 非国家队重仓同指数参照组（如588000对照588080）


# 国家队（中央汇金投资 + 汇金资管）核心监控篮子：15只宽基主力 + 1只同指数对照组(588000)
HUIJIN_CORE_ETFS: List[HuijinETFMeta] = [
    HuijinETFMeta("510300", "沪深300ETF华泰柏瑞", "沪深300", "sh", 82.8),
    HuijinETFMeta("510310", "沪深300ETF易方达", "沪深300", "sh", 85.3),
    HuijinETFMeta("510330", "沪深300ETF华夏", "沪深300", "sh", 88.6),
    HuijinETFMeta("159919", "沪深300ETF嘉实", "沪深300", "sz", 87.3),
    HuijinETFMeta("510050", "上证50ETF华夏", "上证50", "sh", 86.0),
    HuijinETFMeta("510500", "中证500ETF南方", "中证500", "sh", 75.6),
    HuijinETFMeta("159922", "中证500ETF嘉实", "中证500", "sz", 44.3),
    HuijinETFMeta("512500", "中证500ETF华夏", "中证500", "sh", 65.8),
    HuijinETFMeta("512100", "中证1000ETF南方", "中证1000", "sh", 86.4),
    HuijinETFMeta("560010", "中证1000ETF广发", "中证1000", "sh", 91.9),
    HuijinETFMeta("159845", "中证1000ETF华夏", "中证1000", "sz", 86.2),
    HuijinETFMeta("159629", "中证1000ETF富国", "中证1000", "sz", 85.7),
    HuijinETFMeta("159915", "创业板ETF易方达", "创业板", "sz", 54.0),
    HuijinETFMeta("588080", "科创50ETF易方达", "科创50", "sh", 42.0),
    HuijinETFMeta("588000", "科创50ETF华夏(对照)", "科创50", "sh", 0.0, is_control=True),
    HuijinETFMeta("510180", "上证180ETF华安", "上证180", "sh", 91.9),
]

HUIJIN_ETF_MAP: Dict[str, HuijinETFMeta] = {m.code: m for m in HUIJIN_CORE_ETFS}


# 主要板块/行业ETF核心重仓龙头股映射（盘中做T盯盘温度参考）
ETF_LEADER_STOCKS: Dict[str, List[str]] = {
    "159558": ["002371", "688012", "688072", "688120", "300604", "688126", "688082", "688361"],
    "159516": ["002371", "688012", "688072", "688120", "300604", "688126"],
    "512480": ["688981", "002371", "688041", "688256", "688012", "603501"],
    "588000": ["688981", "688041", "688256", "688012", "688111"],
    "588080": ["688981", "688041", "688256", "688012", "688111"],
    "159915": ["300750", "300059", "300760", "300308", "300502"],
    "510300": ["600519", "300750", "601318", "600036", "000333"],
    "510500": ["002371", "300308", "600418", "002463", "601899"],
    "512100": ["300476", "002463", "688041", "300604"],
    "159819": ["300308", "688256", "688041", "002230", "300502"],
    "515050": ["300308", "300502", "002475", "000063", "601138"],
    "562500": ["300124", "002747", "601689", "002050", "688017"],
    "561560": ["600900", "600011", "600795", "601985", "600886"],
    "159326": ["600406", "002028", "600089", "601179", "300274"],
    "516110": ["002594", "601127", "601633", "600104", "000625"],
    "512660": ["600760", "600893", "002179", "600150", "000768"],
    "512400": ["601899", "603993", "601600", "600547", "002460"],
    "512880": ["300059", "600030", "601688", "601211", "601688"],
    "512800": ["600036", "601166", "601398", "601288", "600016"],
    "510880": ["601088", "601919", "601288", "601006", "600036"],
    "515790": ["300274", "601012", "600438", "002459", "688223"],
    "512010": ["600276", "300760", "603259", "600436", "000538"],
    "560080": ["600436", "000538", "000999", "600085", "600332"],
    "512690": ["600519", "000858", "000568", "600809", "002304"],
    "512980": ["002027", "300418", "300058", "002555", "600637"],
    "159852": ["002230", "688111", "600570", "600588", "300033"],
}


# 主要代表性行业/宽基ETF（用于快速客观扫描与盘面温度对照）
REPRESENTATIVE_SECTOR_ETFS: List[Dict[str, str]] = [
    {"code": "159558", "name": "半导体设备ETF易方达", "sector": "半导体设备"},
    {"code": "512480", "name": "半导体ETF", "sector": "半导体"},
    {"code": "159819", "name": "人工智能ETF", "sector": "人工智能"},
    {"code": "515050", "name": "5G通信ETF", "sector": "通信/算力"},
    {"code": "159852", "name": "软件ETF", "sector": "软件/信创"},
    {"code": "562500", "name": "机器人ETF", "sector": "机器人"},
    {"code": "561560", "name": "电力ETF", "sector": "电力"},
    {"code": "159326", "name": "电网设备ETF", "sector": "电网设备"},
    {"code": "516110", "name": "汽车ETF", "sector": "汽车整车"},
    {"code": "515030", "name": "新能源车ETF", "sector": "新能源车"},
    {"code": "515790", "name": "光伏ETF", "sector": "光伏"},
    {"code": "512660", "name": "军工ETF", "sector": "国防军工"},
    {"code": "512400", "name": "有色金属ETF", "sector": "有色金属"},
    {"code": "518880", "name": "黄金ETF", "sector": "黄金"},
    {"code": "515220", "name": "煤炭ETF", "sector": "煤炭"},
    {"code": "512880", "name": "证券ETF", "sector": "券商"},
    {"code": "512800", "name": "银行ETF", "sector": "银行"},
    {"code": "510880", "name": "红利ETF", "sector": "高股息红利"},
    {"code": "512010", "name": "医药ETF", "sector": "医药"},
    {"code": "560080", "name": "中药ETF", "sector": "中药"},
    {"code": "512170", "name": "医疗ETF", "sector": "医疗"},
    {"code": "512690", "name": "酒ETF", "sector": "白酒消费"},
    {"code": "512980", "name": "传媒ETF", "sector": "传媒游戏"},
    {"code": "513180", "name": "恒生科技ETF", "sector": "港股科技"},
    {"code": "510300", "name": "沪深300ETF", "sector": "宽基"},
    {"code": "510500", "name": "中证500ETF", "sector": "宽基"},
    {"code": "512100", "name": "中证1000ETF", "sector": "宽基"},
    {"code": "159915", "name": "创业板ETF", "sector": "宽基"},
    {"code": "588080", "name": "科创50ETF易方达", "sector": "宽基"},
]
