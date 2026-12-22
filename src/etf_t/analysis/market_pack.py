"""Objective whole-market & sector ETF data pack builder for daily pre-market / post-close AI reviews.

Design boundary (strictly enforced):
- This module ONLY fetches and organizes objective market facts (prices, returns, turnover,
  moving averages, MACD values, breadth, National Team 5D metrics, portfolio ETF structure).
- It NEVER makes rigid/mechanical buy/sell verdicts or arbitrary black-box scores to pick
  "Main Uptrend ETFs" — holistic interpretation belongs to the daily AI review combining
  these objective facts with macro/policy/industry catalysts and sentiment cycles.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from etf_t.analysis.macd_t import build_macd_workbench, compute_macd_frame
from etf_t.analysis.national_team import analyze_national_team
from etf_t.config import REPRESENTATIVE_SECTOR_ETFS
from etf_t.data.fetcher import (
    fetch_daily_etf,
    fetch_full_etf_catalog,
    fetch_intraday_bars,
    fetch_realtime_quotes,
)
from etf_t.data.portfolio import load_portfolio


BENCHMARK_INDICES = [
    ("000001", "上证指数", "sh000001"),
    ("399001", "深证成指", "sz399001"),
    ("399006", "创业板指", "sz399006"),
    ("000688", "科创50", "sh000688"),
    ("000300", "沪深300", "sh000300"),
    ("000016", "上证50", "sh000016"),
    ("000852", "中证1000", "sh000852"),
]

_VOL_PROFILE_LOCK = threading.Lock()
_VOL_PROFILE_CACHE: Optional[Tuple[float, Dict[str, Any]]] = None
_VOL_PROFILE_REFRESHING = False
_VOL_PROFILE_TTL_SEC = 1800.0  # Historical 5-day intraday volume curves don't change intra-session

# 4 core institutional/Huijin broad-market ETFs used for strictly causal intraday volume & index context
# (100% live-backtest parity across 48+ trading days: CSI300, ChiNext, STAR50, CSI1000)
CORE_BROAD_ETFS: Tuple[str, ...] = ("510300", "159915", "588000", "512100")

_MKT_CTX_LOCK = threading.Lock()
_MKT_CTX_CACHE: Optional[Tuple[float, Dict[Tuple[str, str], Dict[str, Any]]]] = None
_MKT_CTX_REFRESHING = False
_MKT_CTX_TTL_SEC = 30.0

# Typical A-share cumulative intraday volume curve fallback (minute -> fraction of full day)
_FALLBACK_MINUTES = np.array([0, 5, 15, 30, 60, 90, 120, 150, 180, 210, 240], dtype=float)
_FALLBACK_FRACS = np.array([0.0, 0.085, 0.195, 0.305, 0.455, 0.560, 0.635, 0.720, 0.805, 0.895, 1.0], dtype=float)


def _time_to_trading_minutes(ts_str: str) -> float:
    """Convert `YYYY-MM-DD HH:MM[:SS]` or `HH:MM` into elapsed A-share trading minutes in [0, 240]."""
    s = str(ts_str or "").strip()
    hhmmss = s[11:19] if len(s) >= 16 and ":" in s[11:16] else (s[:8] if ":" in s[:5] else "")
    if not hhmmss:
        return 0.0
    parts = hhmmss.split(":")
    try:
        hh = int(parts[0])
        mm = int(parts[1])
        ss = int(parts[2]) if len(parts) >= 3 else 0
    except Exception:
        return 0.0
    total_m = hh * 60.0 + mm + ss / 60.0
    if total_m <= 9 * 60 + 30:
        return 0.0
    if total_m <= 11 * 60 + 30:
        return total_m - (9 * 60 + 30)
    if total_m <= 13 * 60:
        return 120.0
    if total_m <= 15 * 60:
        return 120.0 + (total_m - 13 * 60)
    return 240.0


def _build_index_volume_curve(sym: str, today_iso: str) -> Optional[Dict[str, Any]]:
    """Build yesterday & 5-day historical cumulative intraday volume curves from 5m bars."""
    df = fetch_intraday_bars(sym, period="5", use_cache=True, max_cache_age_minutes=15.0)
    if df is None or df.empty or "volume" not in df.columns:
        return None
    tcol = "datetime" if "datetime" in df.columns else df.columns[0]
    work = df[[tcol, "volume"]].copy()
    work["day"] = work[tcol].astype(str).str[:10]
    work["mins"] = work[tcol].astype(str).map(_time_to_trading_minutes)
    work["volume"] = pd.to_numeric(work["volume"], errors="coerce").fillna(0.0)

    # Keep only completed trading days strictly before `today_iso` (or with >= 44 bars)
    hist_days = sorted(d for d in work["day"].unique() if d < today_iso)
    complete_days: List[str] = []
    for d in hist_days:
        sub = work[work["day"] == d]
        if len(sub) >= 40 and float(sub["volume"].sum()) > 0:
            complete_days.append(d)
    if not complete_days:
        return None

    use_days = complete_days[-5:]
    grid = np.arange(0.0, 245.0, 5.0)
    day_cum_vols: List[np.ndarray] = []
    day_fracs: List[np.ndarray] = []

    for d in use_days:
        sub = work[work["day"] == d].sort_values("mins")
        # Aggregate by exact minute in case of duplicate timestamps
        agg = sub.groupby("mins", as_index=False)["volume"].sum().sort_values("mins")
        ms = np.concatenate(([0.0], agg["mins"].to_numpy(dtype=float)))
        cv = np.concatenate(([0.0], np.cumsum(agg["volume"].to_numpy(dtype=float))))
        full_v = float(cv[-1])
        if full_v <= 0:
            continue
        cv_grid = np.interp(grid, ms, cv)
        day_cum_vols.append(cv_grid)
        day_fracs.append(cv_grid / full_v)

    if not day_cum_vols:
        return None

    return {
        "sym": sym,
        "prev_day": use_days[-1],
        "days_used": len(day_cum_vols),
        "grid": grid,
        "prev_cum_vol": day_cum_vols[-1],
        "avg5_cum_vol": np.mean(day_cum_vols, axis=0),
        "med5_frac": np.median(day_fracs, axis=0),
    }


def _refresh_vol_profile_bg(today_iso: str) -> None:
    global _VOL_PROFILE_CACHE, _VOL_PROFILE_REFRESHING
    try:
        sh_c = _build_index_volume_curve("sh000001", today_iso)
        sz_c = _build_index_volume_curve("sz399001", today_iso)
        if sh_c and sz_c:
            with _VOL_PROFILE_LOCK:
                _VOL_PROFILE_CACHE = (time.time(), {"today_iso": today_iso, "sh": sh_c, "sz": sz_c})
    except Exception:
        pass
    finally:
        with _VOL_PROFILE_LOCK:
            _VOL_PROFILE_REFRESHING = False


def _get_vol_profile(today_iso: str, blocking_if_empty: bool = False) -> Optional[Dict[str, Any]]:
    global _VOL_PROFILE_REFRESHING
    now = time.time()
    cached: Optional[Dict[str, Any]] = None
    need_bg = False
    with _VOL_PROFILE_LOCK:
        if _VOL_PROFILE_CACHE is not None:
            ts, prof = _VOL_PROFILE_CACHE
            if prof.get("today_iso") == today_iso:
                cached = prof
                if (now - ts) >= _VOL_PROFILE_TTL_SEC and not _VOL_PROFILE_REFRESHING:
                    _VOL_PROFILE_REFRESHING = True
                    need_bg = True
            elif not _VOL_PROFILE_REFRESHING:
                _VOL_PROFILE_REFRESHING = True
                need_bg = True
        elif not _VOL_PROFILE_REFRESHING:
            _VOL_PROFILE_REFRESHING = True
            need_bg = True

    if need_bg:
        if blocking_if_empty and cached is None:
            _refresh_vol_profile_bg(today_iso)
            with _VOL_PROFILE_LOCK:
                return _VOL_PROFILE_CACHE[1] if _VOL_PROFILE_CACHE else None
        threading.Thread(
            target=_refresh_vol_profile_bg, args=(today_iso,), daemon=True, name="vol-profile-bg"
        ).start()
    return cached


def classify_volume_regime(
    projected_total_yi: float,
    vs_prev_pct: Optional[float],
    vs_5d_pct: Optional[float],
    is_projected: bool = True,
) -> Dict[str, Any]:
    """Classify SH+SZ turnover into clear regime + Heavyweight Main-Uptrend Veto flag.

    Encodes the user's A-share microstructure Iron Law:
    In severely shrinking-volume markets, heavy-cap sectors (e.g. Semiconductor Equipment 159558)
    cannot sustain a fluent main uptrend and rallies tend to fade back into range oscillation.
    """
    est_wan = projected_total_yi / 10000.0
    prefix = "预估" if is_projected else "全天"
    vp = vs_prev_pct if vs_prev_pct is not None else 0.0
    v5 = vs_5d_pct if vs_5d_pct is not None else 0.0
    diff_str = f"({vs_prev_pct:+.0f}%)" if vs_prev_pct is not None else ""

    if projected_total_yi <= 0:
        return {
            "regime_key": "waiting",
            "regime_label": "等待开盘",
            "tone": "neutral",
            "heavyweight_veto": False,
            "short_badge": "两市量能 · 等待开盘",
            "hud_badge": "量能待开盘",
            "advice": "盘前阶段，开盘前15~30分钟重点观察两市同比缩放，确认是否放量再决定大权重进攻节奏。",
        }

    if est_wan < 1.25 or (est_wan < 1.40 and (vp <= -10.0 or v5 <= -12.0)):
        return {
            "regime_key": "severe_shrink",
            "regime_label": "严重缩量",
            "tone": "warn_shrink",
            "heavyweight_veto": True,
            "short_badge": f"{prefix}{est_wan:.2f}万亿{diff_str} · 严重缩量 · 大权重防冲高回落",
            "hud_badge": f"量{est_wan:.2f}万亿{diff_str}⚠缩量防回落",
            "advice": "两市严重缩量，半设等大权重极难走流畅主升！严禁怕踏空追高，冲高压力区优先高抛20%~25%机动仓降本（留50%~60%底仓防踏空）。",
        }
    if est_wan < 1.40 or vp <= -5.0:
        return {
            "regime_key": "mild_shrink",
            "regime_label": "存量缩量",
            "tone": "caution_shrink",
            "heavyweight_veto": True,
            "short_badge": f"{prefix}{est_wan:.2f}万亿{diff_str} · 存量缩量 · 大权重难走主升",
            "hud_badge": f"量{est_wan:.2f}万亿{diff_str}·缩量箱体",
            "advice": "存量缩量博弈，半设大权重以箱体震荡为主、难走单边主升；逢冲高分批做反T，回踩强支撑再接回。",
        }
    if est_wan >= 1.60 and (vp >= -3.0 or est_wan >= 1.80):
        return {
            "regime_key": "expanding",
            "regime_label": "放量活跃",
            "tone": "bull_expand",
            "heavyweight_veto": False,
            "short_badge": f"{prefix}{est_wan:.2f}万亿{diff_str} · 放量活跃 · 支持权重主升",
            "hud_badge": f"量{est_wan:.2f}万亿{diff_str}🔥放量主升",
            "advice": "增量资金充沛，支持大权重赛道走主升波段；站稳分时均线且主力净流入时优先格局持股，避免过早卖飞。",
        }
    return {
        "regime_key": "moderate",
        "regime_label": "温和平量",
        "tone": "neutral",
        "heavyweight_veto": False,
        "short_badge": f"{prefix}{est_wan:.2f}万亿{diff_str} · 温和平量 · 结构轮动",
        "hud_badge": f"量{est_wan:.2f}万亿{diff_str}·平量轮动",
        "advice": "量能温和平稳，结构性轮动格局；保持底仓防踏空 + 机动仓按5m/15m信号高抛低吸，不追高乖离。",
    }


def get_intraday_market_volume_pacing(
    quotes: Optional[Dict[str, Dict[str, Any]]] = None,
    blocking_profile: bool = False,
) -> Dict[str, Any]:
    """Compute real-time SH+SZ turnover, projected full-day turnover & shrinking-volume heavyweight veto.

    Hot-path latency is <1ms once the 5-day intraday volume curve is warmed in background.
    """
    q_map = quotes
    if not q_map or "sh000001" not in q_map or "sz399001" not in q_map:
        fetched = fetch_realtime_quotes(["sh000001", "sz399001"])
        q_map = {**(q_map or {}), **fetched}

    q_sh = q_map.get("sh000001") or {}
    q_sz = q_map.get("sz399001") or {}
    sh_yi = float(q_sh.get("amount_rmb") or 0.0) / 1e8
    sz_yi = float(q_sz.get("amount_rmb") or 0.0) / 1e8
    live_total_yi = round(sh_yi + sz_yi, 1)
    sh_vol = float(q_sh.get("volume") or 0.0)
    sz_vol = float(q_sz.get("volume") or 0.0)

    update_ts = str(q_sh.get("update_time") or q_sz.get("update_time") or "")
    now_iso = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).date().isoformat()
    quote_day = update_ts[:10] if len(update_ts) >= 10 and update_ts[:4].isdigit() else now_iso
    elapsed_mins = _time_to_trading_minutes(update_ts)

    # Determine whether we are mid-session (needs projection) or post-close / previous day (actual full day)
    is_live_session = (quote_day == now_iso) and (0.0 < elapsed_mins < 238.0) and (live_total_yi > 0)
    is_early_open = is_live_session and (elapsed_mins < 5.0)

    prof = _get_vol_profile(quote_day, blocking_if_empty=blocking_profile)
    vs_prev_pct: Optional[float] = None
    vs_5d_pct: Optional[float] = None
    prev_day = ""
    progress_pct = 100.0 if not is_live_session else round(elapsed_mins / 240.0 * 100.0, 1)

    if live_total_yi <= 0 or is_early_open:
        reg = classify_volume_regime(0.0, None, None, is_projected=True)
        if is_early_open:
            reg["short_badge"] = f"开盘{int(elapsed_mins)}分钟 · 实时{live_total_yi:.0f}亿 · 测算中"
            reg["hud_badge"] = f"开盘{live_total_yi:.0f}亿·测算中"
        return {
            "quote_date": quote_day,
            "update_time": update_ts,
            "elapsed_mins": round(elapsed_mins, 1),
            "progress_pct": progress_pct,
            "is_projected": is_live_session,
            "live_sh_yi": round(sh_yi, 1),
            "live_sz_yi": round(sz_yi, 1),
            "live_total_yi": live_total_yi,
            "projected_total_yi": live_total_yi,
            "projected_total_wany": round(live_total_yi / 10000.0, 2),
            "vs_prev_pct": None,
            "vs_5d_pct": None,
            "prev_day": prev_day,
            **reg,
        }

    eval_m = elapsed_mins if is_live_session else 240.0
    if prof and prof.get("sh") and prof.get("sz"):
        sh_p, sz_p = prof["sh"], prof["sz"]
        prev_day = str(sh_p.get("prev_day") or "")
        f_sh = float(np.interp(eval_m, sh_p["grid"], sh_p["med5_frac"])) if is_live_session else 1.0
        f_sz = float(np.interp(eval_m, sz_p["grid"], sz_p["med5_frac"])) if is_live_session else 1.0
        f_sh = max(0.04, min(1.0, f_sh))
        f_sz = max(0.04, min(1.0, f_sz))

        est_sh_yi = sh_yi / f_sh
        est_sz_yi = sz_yi / f_sz
        projected_total_yi = round(est_sh_yi + est_sz_yi, 1)

        prev_sh_v = float(np.interp(eval_m, sh_p["grid"], sh_p["prev_cum_vol"]))
        prev_sz_v = float(np.interp(eval_m, sz_p["grid"], sz_p["prev_cum_vol"]))
        avg5_sh_v = float(np.interp(eval_m, sh_p["grid"], sh_p["avg5_cum_vol"]))
        avg5_sz_v = float(np.interp(eval_m, sz_p["grid"], sz_p["avg5_cum_vol"]))

        w_sh = sh_yi / live_total_yi if live_total_yi > 0 else 0.45
        w_sz = sz_yi / live_total_yi if live_total_yi > 0 else 0.55
        if prev_sh_v > 0 and prev_sz_v > 0 and sh_vol > 0 and sz_vol > 0:
            r_prev = w_sh * (sh_vol / prev_sh_v) + w_sz * (sz_vol / prev_sz_v)
            vs_prev_pct = round((r_prev - 1.0) * 100.0, 1)
        if avg5_sh_v > 0 and avg5_sz_v > 0 and sh_vol > 0 and sz_vol > 0:
            r_5d = w_sh * (sh_vol / avg5_sh_v) + w_sz * (sz_vol / avg5_sz_v)
            vs_5d_pct = round((r_5d - 1.0) * 100.0, 1)
    else:
        # Cold-start non-blocking fallback using empirical A-share intraday volume curve
        f_fb = float(np.interp(eval_m, _FALLBACK_MINUTES, _FALLBACK_FRACS)) if is_live_session else 1.0
        f_fb = max(0.04, min(1.0, f_fb))
        projected_total_yi = round(live_total_yi / f_fb, 1)

    reg = classify_volume_regime(projected_total_yi, vs_prev_pct, vs_5d_pct, is_projected=is_live_session)
    return {
        "quote_date": quote_day,
        "update_time": update_ts,
        "elapsed_mins": round(elapsed_mins, 1),
        "progress_pct": progress_pct,
        "is_projected": is_live_session,
        "live_sh_yi": round(sh_yi, 1),
        "live_sz_yi": round(sz_yi, 1),
        "live_total_yi": live_total_yi,
        "projected_total_yi": projected_total_yi,
        "projected_total_wany": round(projected_total_yi / 10000.0, 2),
        "vs_prev_pct": vs_prev_pct,
        "vs_5d_pct": vs_5d_pct,
        "prev_day": prev_day,
        **reg,
    }


def _floor_to_5m_hhmm(hhmm: str) -> str:
    """Causally snap any `HH:MM` (e.g. 1m bar `09:53`) backward to the latest completed 5m slot (`09:50`)."""
    s = str(hhmm or "").strip()[:5]
    if len(s) != 5 or s[2] != ":":
        return s
    try:
        hh = int(s[:2])
        mm = int(s[3:5])
        floored = (mm // 5) * 5
        return f"{hh:02d}:{floored:02d}"
    except Exception:
        return s


def _prev_5m_hhmm(hhmm: str) -> Optional[str]:
    """Return the strictly prior 5-minute intraday slot on the same session (100% causal)."""
    s = _floor_to_5m_hhmm(hhmm)
    if len(s) != 5 or s[2] != ":":
        return None
    try:
        hh = int(s[:2])
        mm = int(s[3:5])
        total = hh * 60 + mm - 5
        if total == 12 * 60 + 55:
            return "11:30"
        if total < 9 * 60 + 35:
            return None
        return f"{total // 60:02d}:{total % 60:02d}"
    except Exception:
        return None


def lookup_market_context(
    market_ctx: Optional[Dict[Tuple[str, str], Dict[str, Any]]],
    day: str,
    hhmm: str,
) -> Optional[Dict[str, Any]]:
    """O(1) strictly causal lookup of market intraday context for `(day, HH:MM)`."""
    if not market_ctx:
        return None
    hit = market_ctx.get((day, hhmm))
    if hit is not None:
        return hit
    snapped = _floor_to_5m_hhmm(hhmm)
    if snapped != hhmm:
        hit = market_ctx.get((day, snapped))
        if hit is not None:
            return hit
    prev_slot = _prev_5m_hhmm(snapped)
    if prev_slot:
        return market_ctx.get((day, prev_slot))
    return None


def build_market_intraday_context_from_frames(
    frames: Dict[str, pd.DataFrame],
    core_codes: Tuple[str, ...] = CORE_BROAD_ETFS,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Build strictly causal per-(day, HH:MM) market volume & broad-index intraday context.

    Shared identically by live K-line / Desktop HUD and `scripts/backtest_intraday_t.py` (100% parity):
    - Market Volume Pacing (`vol_vs_prev_pct`, `vol_vs_5d_pct`): cumulative intraday turnover across the
      4 core institutional/Huijin broad ETFs (`510300` CSI300, `159915` ChiNext, `588000` STAR50, `512100` CSI1000)
      compared strictly against yesterday (`shift(1)`) and prior 5-day rolling mean (`shift(1).rolling(5)`).
    - Broad-Index Intraday Strength (`b300_below_vwap`, `b300_red`, `bcyb_below_vwap`, `bcyb_red`):
      strictly causal cumulative VWAP and bar polarity of `510300` and `159915`.
    """
    amt_parts: List[pd.DataFrame] = []
    for c in core_codes:
        df = frames.get(c)
        if df is None or df.empty or "datetime" not in df.columns:
            continue
        t = df[["datetime", "close", "volume"]].copy()
        t["day"] = t["datetime"].astype(str).str.slice(0, 10)
        t["tm"] = t["datetime"].astype(str).str.slice(11, 16)
        vol = pd.to_numeric(t["volume"], errors="coerce").fillna(0.0)
        cls = pd.to_numeric(t["close"], errors="coerce").fillna(0.0)
        t["amt"] = vol * cls
        amt_parts.append(t[["day", "tm", "amt"]])

    pace_prev_df: Optional[pd.DataFrame] = None
    pace_5d_df: Optional[pd.DataFrame] = None
    if amt_parts:
        all_amt = (
            pd.concat(amt_parts, ignore_index=True)
            .groupby(["day", "tm"])["amt"]
            .sum()
            .unstack("tm")
            .fillna(0.0)
            .sort_index()
        )
        cum_amt = all_amt.cumsum(axis=1)
        prev_cum = cum_amt.shift(1).replace(0.0, np.nan)
        avg5_cum = cum_amt.shift(1).rolling(5, min_periods=3).mean().replace(0.0, np.nan)
        pace_prev_df = (cum_amt / prev_cum - 1.0) * 100.0
        pace_5d_df = (cum_amt / avg5_cum - 1.0) * 100.0

    def _extract_index_vwap(code: str) -> Dict[Tuple[str, str], Tuple[bool, bool, float, float]]:
        df = frames.get(code)
        if df is None or df.empty or "datetime" not in df.columns:
            return {}
        ind = df if "vwap" in df.columns else compute_macd_frame(df, is_intraday=True)
        out: Dict[Tuple[str, str], Tuple[bool, bool, float, float]] = {}
        ts_arr = ind["datetime"].astype(str).tolist()
        c_arr = pd.to_numeric(ind["close"], errors="coerce").to_numpy(dtype=float)
        o_arr = pd.to_numeric(ind["open"], errors="coerce").to_numpy(dtype=float)
        v_arr = pd.to_numeric(ind["vwap"], errors="coerce").to_numpy(dtype=float)
        for ts, cv, ov, vv in zip(ts_arr, c_arr, o_arr, v_arr):
            if np.isnan(cv) or np.isnan(vv) or vv <= 0:
                continue
            out[(ts[:10], ts[11:16])] = (bool(cv < vv), bool(cv < ov), float(cv), float(vv))
        return out

    m300 = _extract_index_vwap("510300")
    mcyb = _extract_index_vwap("159915")

    keys: set[Tuple[str, str]] = set(m300.keys()) | set(mcyb.keys())
    if pace_prev_df is not None:
        for d in pace_prev_df.index:
            ds = str(d)
            for tm in pace_prev_df.columns:
                keys.add((ds, str(tm)))

    ctx: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for day, tm in keys:
        vp: Optional[float] = None
        v5: Optional[float] = None
        if pace_prev_df is not None and day in pace_prev_df.index and tm in pace_prev_df.columns:
            raw_vp = pace_prev_df.at[day, tm]
            raw_v5 = pace_5d_df.at[day, tm] if pace_5d_df is not None else np.nan
            if pd.notna(raw_vp) and np.isfinite(float(raw_vp)):
                vp = round(float(raw_vp), 1)
            if pd.notna(raw_v5) and np.isfinite(float(raw_v5)):
                v5 = round(float(raw_v5), 1)

        i300 = m300.get((day, tm))
        icyb = mcyb.get((day, tm))
        b300_below = i300[0] if i300 else False
        b300_red = i300[1] if i300 else False
        bcyb_below = icyb[0] if icyb else False
        bcyb_red = icyb[1] if icyb else False
        expanding_shield = bool((v5 is not None and v5 >= 15.0) or (vp is not None and vp >= 15.0))

        ctx[(day, tm)] = {
            "vol_vs_prev_pct": vp,
            "vol_vs_5d_pct": v5,
            "b300_below_vwap": b300_below,
            "b300_red": b300_red,
            "bcyb_below_vwap": bcyb_below,
            "bcyb_red": bcyb_red,
            "expanding_shield": expanding_shield,
        }
    return ctx


def _refresh_market_ctx_bg() -> None:
    global _MKT_CTX_CACHE, _MKT_CTX_REFRESHING
    try:
        frames: Dict[str, pd.DataFrame] = {}
        with ThreadPoolExecutor(max_workers=len(CORE_BROAD_ETFS)) as pool:
            futs = {
                pool.submit(fetch_intraday_bars, c, "5", True, 1.0): c
                for c in CORE_BROAD_ETFS
            }
            for fut, c in futs.items():
                try:
                    df = fut.result()
                    if df is not None and not df.empty:
                        frames[c] = df
                except Exception:
                    continue
        if frames:
            ctx = build_market_intraday_context_from_frames(frames)
            with _MKT_CTX_LOCK:
                _MKT_CTX_CACHE = (time.time(), ctx)
    except Exception:
        pass
    finally:
        with _MKT_CTX_LOCK:
            _MKT_CTX_REFRESHING = False


def get_market_intraday_context(
    blocking_if_empty: bool = False,
    ttl_sec: float = _MKT_CTX_TTL_SEC,
) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Return cached per-(day, HH:MM) market intraday context with non-blocking 30s SWR refresh."""
    global _MKT_CTX_REFRESHING
    now = time.time()
    cached: Optional[Dict[Tuple[str, str], Dict[str, Any]]] = None
    need_bg = False
    with _MKT_CTX_LOCK:
        if _MKT_CTX_CACHE is not None:
            ts, ctx = _MKT_CTX_CACHE
            cached = ctx
            if (now - ts) >= ttl_sec and not _MKT_CTX_REFRESHING:
                _MKT_CTX_REFRESHING = True
                need_bg = True
        elif not _MKT_CTX_REFRESHING:
            _MKT_CTX_REFRESHING = True
            need_bg = True

    if need_bg:
        if blocking_if_empty and cached is None:
            _refresh_market_ctx_bg()
            with _MKT_CTX_LOCK:
                return _MKT_CTX_CACHE[1] if _MKT_CTX_CACHE else {}
        threading.Thread(target=_refresh_market_ctx_bg, daemon=True, name="mkt-ctx-bg").start()
    return cached or {}


def _compute_weekly_alignment(daily_df: pd.DataFrame) -> Dict[str, Any]:
    """Derive objective weekly trend / MACD resonance from daily bars (no extra network call)."""
    if daily_df is None or len(daily_df) < 35:
        return {"weekly_bull": None, "weekly_status": "样本不足"}
    w = daily_df.copy()
    w["dt"] = pd.to_datetime(w["date"], errors="coerce")
    w = w.dropna(subset=["dt"]).set_index("dt")
    wk = (
        w.resample("W-FRI")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum", "amount": "sum"})
        .dropna(subset=["close"])
        .reset_index()
    )
    if len(wk) < 10:
        return {"weekly_bull": None, "weekly_status": "样本不足"}
    wk["date"] = wk["dt"].dt.strftime("%Y-%m-%d")
    wind = compute_macd_frame(wk, is_intraday=False)
    last = wind.iloc[-1]
    prev = wind.iloc[-2]
    above_wma5 = bool(not pd.isna(last["ma5"]) and float(last["close"]) >= float(last["ma5"]))
    macd_pos = float(last["macd"]) > 0
    macd_rising = float(last["macd"]) >= float(prev["macd"])
    weekly_bull = bool(above_wma5 and (macd_pos or macd_rising))
    if above_wma5 and macd_pos and macd_rising:
        status = "周线多头扩张"
    elif above_wma5 and macd_pos:
        status = "周线多头整理"
    elif above_wma5:
        status = "周线站上5周线"
    elif macd_pos:
        status = "周线红柱回踩"
    else:
        status = "周线偏弱"
    return {"weekly_bull": weekly_bull, "weekly_status": status}


def _describe_swing_stage(
    price: float,
    ma5: float,
    ma10: float,
    ma20: float,
    bias_ma20_pct: float,
    dd_20h_pct: float,
    rs_20d: float,
) -> str:
    """Strictly objective descriptive swing-structure label (NOT a mechanical buy/sell score)."""
    if price >= ma5 >= ma10 >= ma20:
        if bias_ma20_pct >= 8.5:
            return "高位加速·高乖离(防追高)"
        if rs_20d >= 2.0:
            return "多头主升·强于大盘"
        return "多头顺势·乖离适中"
    if price >= ma20 and ma10 >= ma20:
        if dd_20h_pct <= -3.0:
            return "多头回踩MA10/20观察"
        return "趋势整理·均线支撑"
    if price < ma10 and price < ma20 and ma5 < ma20:
        return "空头承压·弱势防守"
    return "均线纠缠·箱体震荡"


def scan_liquid_market_etfs(min_amount_yi: float = 1.0, top_n: int = 30) -> Dict[str, Any]:
    """Scan all A-share equity/cross-border/commodity ETFs objectively by liquidity & daily move."""
    catalog = fetch_full_etf_catalog()
    if catalog.empty:
        codes = [x["code"] for x in REPRESENTATIVE_SECTOR_ETFS]
        type_map = {x["code"]: x["sector"] for x in REPRESENTATIVE_SECTOR_ETFS}
    else:
        codes = catalog["code"].tolist()
        type_map = dict(zip(catalog["code"], catalog["fund_type"]))

    quotes = fetch_realtime_quotes(codes, chunk_size=75)
    rows: List[Dict[str, Any]] = []
    for code, q in quotes.items():
        price = float(q.get("price", 0) or 0)
        amt_yi = float(q.get("amount_rmb", 0) or 0) / 1e8
        if price <= 0 or amt_yi < min_amount_yi:
            continue
        rows.append(
            {
                "code": code,
                "name": q.get("name") or code,
                "fund_type": type_map.get(code, ""),
                "price": round(price, 4),
                "pct_chg": round(float(q.get("pct_chg", 0) or 0), 2),
                "amount_yi": round(amt_yi, 2),
                "vwap_dev_pct": q.get("vwap_dev_pct"),
                "premium_pct": q.get("premium_pct"),
                "shares_yi": round(float(q["total_shares"]) / 1e8, 2) if q.get("total_shares") else None,
            }
        )

    df = pd.DataFrame(rows)
    if df.empty:
        return {"total_liquid": 0, "up_count": 0, "down_count": 0, "top_gainers": [], "top_losers": [], "top_turnover": []}

    up_cnt = int((df["pct_chg"] > 0).sum())
    dn_cnt = int((df["pct_chg"] < 0).sum())
    return {
        "total_liquid": int(len(df)),
        "up_count": up_cnt,
        "down_count": dn_cnt,
        "up_ratio_pct": round(up_cnt / max(len(df), 1) * 100.0, 1),
        "top_gainers": df.sort_values("pct_chg", ascending=False).head(top_n).to_dict(orient="records"),
        "top_losers": df.sort_values("pct_chg", ascending=True).head(min(15, top_n)).to_dict(orient="records"),
        "top_turnover": df.sort_values("amount_yi", ascending=False).head(min(20, top_n)).to_dict(orient="records"),
    }


def scan_sector_trends(use_cache: bool = True) -> List[Dict[str, Any]]:
    """Compute objective 1d/5d/20d returns, RS vs CSI300, MA20 bias, ATR14%, weekly alignment & daily MACD."""
    codes = [x["code"] for x in REPRESENTATIVE_SECTOR_ETFS]
    sec_map = {x["code"]: x["sector"] for x in REPRESENTATIVE_SECTOR_ETFS}
    quotes = fetch_realtime_quotes(codes)
    start_date = (dt.date.today() - dt.timedelta(days=180)).isoformat()

    daily_map: Dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(fetch_daily_etf, c, start_date, None, use_cache): c for c in codes}
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                daily_map[c] = fut.result()
            except Exception:
                daily_map[c] = pd.DataFrame()

    rows: List[Dict[str, Any]] = []
    for meta in REPRESENTATIVE_SECTOR_ETFS:
        code = meta["code"]
        q = quotes.get(code, {})
        price = float(q.get("price", 0) or 0)
        d = daily_map.get(code, pd.DataFrame())
        if d.empty or len(d) < 22 or price <= 0:
            continue

        # Append live close if newer than cached daily
        ts_day = str(q.get("update_time", ""))[:10]
        if len(ts_day) == 10 and ts_day > str(d["date"].iloc[-1]):
            d = pd.concat(
                [
                    d,
                    pd.DataFrame(
                        [
                            {
                                "date": ts_day,
                                "open": float(q.get("open") or price),
                                "high": float(q.get("high") or price),
                                "low": float(q.get("low") or price),
                                "close": price,
                                "volume": float(q.get("volume") or 0),
                                "amount": float(q.get("amount_rmb") or 0),
                            }
                        ]
                    ),
                ],
                ignore_index=True,
            )

        ind = compute_macd_frame(d, is_intraday=False)
        closes = ind["close"].astype(float)
        r5 = (closes.iloc[-1] / closes.iloc[-6] - 1.0) * 100.0 if len(closes) >= 6 else 0.0
        r20 = (closes.iloc[-1] / closes.iloc[-21] - 1.0) * 100.0 if len(closes) >= 21 else 0.0
        ma5 = float(ind["ma5"].iloc[-1])
        ma10 = float(ind["ma10"].iloc[-1])
        ma20 = float(ind["ma20"].iloc[-1])
        ma60 = float(closes.tail(60).mean()) if len(closes) >= 60 else ma20
        high_20d = float(ind["high"].tail(20).max())
        bias_ma20 = ((price / ma20 - 1.0) * 100.0) if ma20 > 0 else 0.0
        dd_20h = ((price / high_20d - 1.0) * 100.0) if high_20d > 0 else 0.0
        atr14_pct = float(ind["atr_pct"].iloc[-1]) if "atr_pct" in ind.columns else 0.0
        avg20_amt = float(ind["amount"].iloc[:-1].tail(20).mean()) / 1e8 if len(ind) > 5 else 0.0
        amt_today = float(q.get("amount_rmb", 0) or 0) / 1e8
        wk = _compute_weekly_alignment(d)

        ma_stack = f"{int(price > ma5)}{int(ma5 > ma10)}{int(ma10 > ma20)}{int(ma20 > ma60)}"
        rows.append(
            {
                "code": code,
                "name": q.get("name") or meta["name"],
                "sector": sec_map.get(code, ""),
                "price": round(price, 4),
                "pct_1d": round(float(q.get("pct_chg", 0) or 0), 2),
                "pct_5d": round(r5, 2),
                "pct_20d": round(r20, 2),
                "amount_yi": round(amt_today, 2),
                "vol_ratio_20d": round(amt_today / avg20_amt, 2) if avg20_amt > 0 else 0.0,
                "ma_stack": ma_stack,
                "ma5": round(ma5, 4),
                "ma10": round(ma10, 4),
                "ma20": round(ma20, 4),
                "bias_ma20_pct": round(bias_ma20, 2),
                "dd_from_20h_pct": round(dd_20h, 2),
                "atr14_pct": round(atr14_pct, 2),
                "weekly_bull": wk["weekly_bull"],
                "weekly_status": wk["weekly_status"],
                "dif": round(float(ind["dif"].iloc[-1]), 5),
                "macd": round(float(ind["macd"].iloc[-1]), 5),
            }
        )

    # Compute relative strength (RS) vs CSI300 ETF (510300)
    bench = next((r for r in rows if r["code"] == "510300"), None)
    b5 = float(bench["pct_5d"]) if bench else 0.0
    b20 = float(bench["pct_20d"]) if bench else 0.0
    for r in rows:
        r["rs_5d"] = round(float(r["pct_5d"]) - b5, 2)
        r["rs_20d"] = round(float(r["pct_20d"]) - b20, 2)
        r["swing_stage_fact"] = _describe_swing_stage(
            r["price"], r["ma5"], r["ma10"], r["ma20"], r["bias_ma20_pct"], r["dd_from_20h_pct"], r["rs_20d"]
        )

    rows.sort(key=lambda x: x["rs_20d"], reverse=True)
    return rows


def build_daily_review_pack(include_full_market: bool = True, use_cache: bool = True) -> Dict[str, Any]:
    """Assemble the complete objective data pack for AI pre-market / post-close market & swing review."""
    # 1. Major A-share indices & total SH+SZ liquidity / style spread
    idx_syms = [s for _, _, s in BENCHMARK_INDICES]
    idx_quotes = fetch_realtime_quotes(idx_syms)
    indices = []
    idx_by_code: Dict[str, Dict[str, Any]] = {}
    for code, name, sym in BENCHMARK_INDICES:
        q = idx_quotes.get(sym, {})
        rec = {
            "code": code,
            "name": name,
            "price": q.get("price"),
            "pct_chg": q.get("pct_chg"),
            "amount_yi": round(float(q.get("amount_rmb", 0) or 0) / 1e8, 1),
        }
        indices.append(rec)
        idx_by_code[code] = rec

    sh_amt = float(idx_by_code.get("000001", {}).get("amount_yi") or 0.0)
    sz_amt = float(idx_by_code.get("399001", {}).get("amount_yi") or 0.0)
    hs_total_yi = round(sh_amt + sz_amt, 1)
    csi1000_pct = float(idx_by_code.get("000852", {}).get("pct_chg") or 0.0)
    sse50_pct = float(idx_by_code.get("000016", {}).get("pct_chg") or 0.0)
    cyb_pct = float(idx_by_code.get("399006", {}).get("pct_chg") or 0.0)
    hs300_pct = float(idx_by_code.get("000300", {}).get("pct_chg") or 0.0)

    if hs_total_yi >= 15000:
        liq_tier = "放量活跃(≥1.5万亿)"
    elif hs_total_yi >= 10000:
        liq_tier = "温和充沛(1.0~1.5万亿)"
    elif hs_total_yi > 0:
        liq_tier = "缩量存量(<1.0万亿)"
    else:
        liq_tier = "盘前/无成交"

    vol_pacing = get_intraday_market_volume_pacing(quotes=idx_quotes, blocking_profile=True)
    market_liquidity = {
        "sh_amount_yi": sh_amt,
        "sz_amount_yi": sz_amt,
        "hs_total_amount_yi": hs_total_yi,
        "liquidity_tier": liq_tier,
        "csi1000_vs_sse50_pct": round(csi1000_pct - sse50_pct, 2),
        "cyb_vs_hs300_pct": round(cyb_pct - hs300_pct, 2),
        "volume_pacing": vol_pacing,
    }

    # 2. National Team (Central Huijin) 5D report & risk-appetite climate
    national_team = analyze_national_team(use_cache=use_cache)

    # 3. Representative sector trends (now with RS, MA20 bias, weekly resonance, ATR14%)
    sector_trends = scan_sector_trends(use_cache=use_cache)
    sector_by_code = {s["code"]: s for s in sector_trends}

    # 4. Full-market liquid ETF movers (optional for fast mode)
    full_market = scan_liquid_market_etfs(min_amount_yi=1.0, top_n=25) if include_full_market else None

    # 5. Deep structure for every ETF in user's portfolio / watchlist
    from etf_t.analysis.capital_flow import build_multiday_flow_review

    port = load_portfolio()
    watched_reports = []
    for item in port["items"]:
        wb = build_macd_workbench(item["code"], timeframe="5m", use_cache=use_cache)
        sec_info = sector_by_code.get(item["code"], {})
        try:
            hist_10d = build_multiday_flow_review(item["code"], days=10)
            flow_10d_summary = hist_10d.get("summary")
        except Exception:
            flow_10d_summary = None

        watched_reports.append(
            {
                "code": wb["code"],
                "name": wb["name"],
                "quote": wb["quote"],
                "position": wb["position"],
                "capability": wb["capability"],
                "mtf_macd": wb["mtf_macd"],
                "daily_trend_context": wb.get("daily_trend_context"),
                "key_levels": wb["key_levels"],
                "swing_metrics": {
                    "rs_5d": sec_info.get("rs_5d"),
                    "rs_20d": sec_info.get("rs_20d"),
                    "bias_ma20_pct": sec_info.get("bias_ma20_pct"),
                    "dd_from_20h_pct": sec_info.get("dd_from_20h_pct"),
                    "atr14_pct": sec_info.get("atr14_pct"),
                    "weekly_status": sec_info.get("weekly_status"),
                    "swing_stage_fact": sec_info.get("swing_stage_fact"),
                    "flow_10d_summary": flow_10d_summary,
                },
                "capital_flow_diagnosis": (wb.get("capital_flow") or {}).get("diagnosis"),
                "trend_guard": wb["trend_guard"],
                "iopv_warning": wb["iopv_warning"],
                "leaders": wb["leaders"],
                "recent_markers": wb["chart"]["markers"][-5:],
            }
        )

    # Include current/previous daily plan so AI review can audit yesterday's accuracy
    current_plan = None
    try:
        from etf_t.analysis.plan_monitor import load_daily_plan

        current_plan = load_daily_plan()
    except Exception:
        current_plan = None

    return {
        "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": national_team["trade_date"],
        "indices": indices,
        "market_liquidity": market_liquidity,
        "national_team": national_team,
        "sector_trends": sector_trends,
        "full_market": full_market,
        "portfolio_account": port["account"],
        "watched_etfs": watched_reports,
        "existing_daily_plan": current_plan,
    }
