/* Interactive Web Dashboard Controller: Phase-Filtered Intraday T, Watchlist, Real-time K-line Markers & Evolution */

const state = {
  benchmark: null,
  eod: null,
  realtime: null,
  watchlist: [],
  archiveStatus: null,
  rtFilterMode: "ELIGIBLE", // ELIGIBLE (主升/蓄势/自选) | ALL
  klineCode: null,
  klinePeriod: "5m",        // 1m | 5m | 15m | daily
  selectedCategory: "ALL",
  selectedSort: "quality_score",
  selectedStrategy: null,
  pollTimer: null,
  charts: {
    combined: null,
    kline: null,
    detail: null,
    stress: null,
  },
};

function fmtNum(v, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return Number(v).toFixed(digits);
}

function fmtSigned(v, digits = 2, suffix = "") {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  const n = Number(v);
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}${suffix}`;
}

function fmtRmb(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
  return `¥${Math.round(Number(v)).toLocaleString("zh-CN")}`;
}

function dirClass(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "muted";
  const n = Number(v);
  if (n > 0) return "up";
  if (n < 0) return "down";
  return "muted";
}

function showToast(msg, ms = 2800) {
  const el = document.getElementById("status-toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.remove("show"), ms);
}

function escapeHtml(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function phaseBadgeClass(phase) {
  if (phase === "MAIN_UPTREND") return "pill-buy";
  if (phase === "PRE_UPTREND_CONSOLIDATION") return "pill-watch";
  return "pill-neutral";
}

/* ---------- Navigation Tabs ---------- */
function switchTab(target) {
  document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === target));
  document.querySelectorAll(".tab-panel").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `tab-${target}`);
  });
  setTimeout(() => {
    Object.values(state.charts).forEach((ch) => ch && ch.resize());
  }, 60);
}

function initTabs() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      switchTab(target);
      if (target === "realtime" && state.klineCode && !state.charts.kline) {
        loadKline(state.klineCode, state.klinePeriod);
      }
    });
  });
}

/* ---------- Tab 1: Overview & Meta-Regime ---------- */
function renderRegime(regime) {
  if (!regime) return;
  const tag = document.getElementById("regime-tag");
  tag.textContent = `${regime.label_zh} (${regime.regime})`;
  tag.className = `regime-tag regime-${regime.regime}`;

  const ruleHint = [];
  ruleHint.push(regime.allow_pos_t ? "允许正T低吸" : "禁用盲目正T");
  ruleHint.push(regime.allow_reverse_t ? "允许倒T高抛" : "主升禁用常规倒T防卖飞");
  document.getElementById("regime-rule-hint").textContent = `${regime.date || ""} ｜ ${ruleHint.join(" · ")}`;
  document.getElementById("regime-desc").textContent = regime.description || "";
  document.getElementById("regime-exposure-cap").textContent = `总敞口上限 ${Math.round((regime.total_exposure_cap || 0.7) * 100)}%`;

  const kpis = [
    { lbl: "站上MA20宽度", val: `${fmtNum(regime.breadth_ma20, 1)}%`, cls: regime.breadth_ma20 >= 50 ? "up" : "down" },
    { lbl: "站上MA60宽度", val: `${fmtNum(regime.breadth_ma60, 1)}%`, cls: regime.breadth_ma60 >= 50 ? "up" : "down" },
    { lbl: "ETF池日成交额", val: `${fmtNum(regime.turnover_yi, 1)}亿`, cls: "" },
    { lbl: "量能60日分位", val: `${fmtNum(regime.turnover_pctile, 0)}%`, cls: regime.turnover_pctile >= 60 ? "up" : "" },
    { lbl: "领涨5日留存率", val: `${fmtNum(regime.leader_persistence, 0)}%`, cls: regime.leader_persistence >= 40 ? "up" : "warn" },
    { lbl: "行业收益离散度", val: `${fmtNum(regime.dispersion_5d, 2)}%`, cls: "" },
  ];
  document.getElementById("regime-kpis").innerHTML = kpis
    .map((k) => `<div class="mini-kpi"><span class="lbl">${k.lbl}</span><span class="val ${k.cls}">${k.val}</span></div>`)
    .join("");

  const pct = regime.allocation_pct || { core_pct: 55, swing_pct: 25, intraday_cash_pct: 20 };
  const rmb = regime.allocation_rmb || { core_rmb: 110000, swing_rmb: 50000, intraday_cash_rmb: 40000 };
  document.getElementById("seg-core").style.width = `${pct.core_pct}%`;
  document.getElementById("seg-swing").style.width = `${pct.swing_pct}%`;
  document.getElementById("seg-intraday").style.width = `${pct.intraday_cash_pct}%`;
  document.getElementById("alloc-core-rmb").textContent = `${fmtRmb(rmb.core_rmb)} (${pct.core_pct}%)`;
  document.getElementById("alloc-swing-rmb").textContent = `${fmtRmb(rmb.swing_rmb)} (${pct.swing_pct}%)`;
  document.getElementById("alloc-intraday-rmb").textContent = `${fmtRmb(rmb.intraday_cash_rmb)} (${pct.intraday_cash_pct}%)`;
}

function renderOverview(bench) {
  if (!bench) return;
  renderRegime(bench.regime_latest);
  document.getElementById("overview-updated-at").textContent = `实证回测生成于 ${bench.generated_at}`;

  const cov = bench.data_coverage || {};
  document.getElementById("data-coverage-summary").textContent =
    `日线 ${cov.daily_etfs || 20} 只 (${cov.daily_start || ""} ~ ${cov.daily_end || ""}) ｜ 5m实盘K线 ${cov.intraday_5m_days || 0} 交易日 ｜ 权重龙头 ${cov.leader_5m_stocks || 0} 只 ｜ 官方份额 ${cov.sse_share_days || 0} 日`;

  const champs = bench.champions || {};
  const champDefs = [
    { key: champs.best_main_uptrend, label: "主升段·实证冠军", group: bench.main_uptrend },
    { key: champs.best_swing_t, label: "波段T·最高胜率冠军", group: bench.swing_t },
    { key: champs.best_intraday_t, label: "日内T·最高胜率冠军", group: bench.intraday_t },
  ];

  document.getElementById("champions-grid").innerHTML = champDefs
    .map((cd) => {
      const obj = cd.group && cd.group[cd.key];
      if (!obj) return "";
      const m = obj.metrics;
      const meta = obj.meta || {};
      return `
        <article class="champ-card">
          <div>
            <div class="champ-top">
              <span class="champ-cat">${escapeHtml(cd.label)}</span>
              <span class="champ-origin">${escapeHtml(meta.origin || "")}</span>
            </div>
            <h3 class="champ-name">${escapeHtml(meta.title || cd.key)}</h3>
          </div>
          <div class="champ-wr-row">
            <span class="champ-wr">${fmtNum(m.win_rate_pct, 1)}%</span>
            <span class="champ-ci">95%下界 ${fmtNum(m.wilson_ci_low_pct, 1)}% · ${m.wins}/${m.num_trades}笔</span>
          </div>
          <div class="champ-stats">
            <div><span class="k">盈亏比 PF</span><span class="v">${fmtNum(m.profit_factor, 2)}</span></div>
            <div><span class="k">单笔期望</span><span class="v ${dirClass(m.expectancy_pct)}">${fmtSigned(m.expectancy_pct, 2, "%")}</span></div>
            <div><span class="k">扣费净利</span><span class="v ${dirClass(m.total_net_pnl_rmb)}">${fmtSigned(m.total_net_pnl_rmb, 0, "元")}</span></div>
          </div>
        </article>`;
    })
    .join("");

  const comb = bench.combined_portfolio;
  if (!comb) return;
  const cm = comb.combined_metrics;
  const bm = comb.benchmark_bh_metrics;
  document.getElementById("combined-summary-line").textContent =
    `组合构成：45% 核心主升 (${comb.selected_core_strategy}) + 55% 高胜率波段T (${comb.selected_swing_strategy})，另叠加日内T (${comb.selected_intraday_strategy})`;

  document.getElementById("combined-kpis").innerHTML = [
    { lbl: "组合累计收益 (20万起)", val: fmtSigned(cm.total_return_pct, 2, "%"), cls: dirClass(cm.total_return_pct) },
    { lbl: "组合综合胜率", val: `${fmtNum(cm.win_rate_pct, 1)}% (${cm.wins}/${cm.num_trades})`, cls: "up" },
    { lbl: "组合最大回撤 vs 持有", val: `${fmtNum(cm.max_drawdown_pct, 1)}% vs ${fmtNum(bm.max_drawdown_pct, 1)}%`, cls: cm.max_drawdown_pct <= bm.max_drawdown_pct ? "up" : "warn" },
    { lbl: "组合夏普 vs 等权持有", val: `${fmtNum(cm.sharpe, 2)} vs ${fmtNum(bm.sharpe, 2)}`, cls: cm.sharpe >= bm.sharpe ? "up" : "warn" },
  ]
    .map((k) => `<div class="alloc-bar-wrap"><div class="mini-kpi"><span class="lbl">${k.lbl}</span><span class="val ${k.cls}">${k.val}</span></div></div>`)
    .join("");

  renderCombinedChart(comb.equity_curve || []);
}

function renderCombinedChart(curve) {
  const el = document.getElementById("chart-combined-equity");
  if (!el || typeof echarts === "undefined" || !curve.length) return;
  if (!state.charts.combined) state.charts.combined = echarts.init(el);

  const dates = curve.map((p) => p.date);
  state.charts.combined.setOption({
    tooltip: { trigger: "axis" },
    legend: { top: 0, right: 12, textStyle: { fontSize: 12 } },
    grid: { left: 68, right: 42, top: 38, bottom: 32 },
    xAxis: { type: "category", data: dates, axisLine: { lineStyle: { color: "#cfc8ba" } } },
    yAxis: {
      type: "value",
      scale: true,
      axisLabel: { formatter: (v) => `¥${(v / 10000).toFixed(1)}万`, fontFamily: "IBM Plex Mono" },
      splitLine: { lineStyle: { color: "#eeeae0" } },
    },
    series: [
      {
        name: "优选三仓组合(元)",
        type: "line",
        data: curve.map((p) => p.total),
        showSymbol: false,
        itemStyle: { color: "#c43131" },
        lineStyle: { width: 2.5, color: "#c43131" },
        areaStyle: { color: "rgba(196,49,49,0.06)" },
      },
      {
        name: "等权买入持有Benchmark(元)",
        type: "line",
        data: curve.map((p) => p.benchmark_bh),
        showSymbol: false,
        itemStyle: { color: "#4e5a65" },
        lineStyle: { width: 1.8, type: "dashed", color: "#4e5a65" },
      },
    ],
  });
}

/* ---------- Custom Watchlist Management ---------- */
function renderWatchlistChips() {
  const box = document.getElementById("wl-chips-box");
  if (!box) return;
  if (!state.watchlist.length) {
    box.innerHTML = `<span class="section-sub">暂无自选 ETF（输入 6 位代码即可添加，如 513180、588200、159995）</span>`;
    return;
  }
  box.innerHTML = state.watchlist
    .map(
      (it) => `
      <span class="wl-chip" data-code="${escapeHtml(it.code)}" title="点击查看 ${escapeHtml(it.code)} 实时K线与买卖点">
        <span class="mono">${escapeHtml(it.code)}</span>
        <span>${escapeHtml(it.name)}</span>
        ${it.note ? `<span class="muted">(${escapeHtml(it.note)})</span>` : ""}
        <button class="wl-chip-del" data-del="${escapeHtml(it.code)}" type="button" title="移出自选">&times;</button>
      </span>`
    )
    .join("");

  box.querySelectorAll(".wl-chip").forEach((chip) => {
    chip.addEventListener("click", (e) => {
      if (e.target.classList.contains("wl-chip-del")) return;
      const code = chip.dataset.code;
      selectKlineEtf(code, state.klinePeriod);
    });
  });

  box.querySelectorAll(".wl-chip-del").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const code = btn.dataset.del;
      await removeWatchlistCode(code);
    });
  });
}

async function loadWatchlist() {
  try {
    const res = await fetch("/api/watchlist");
    if (!res.ok) return;
    const d = await res.json();
    state.watchlist = d.items || [];
    renderWatchlistChips();
  } catch (err) {
    console.error(err);
  }
}

async function addWatchlistCode() {
  const codeInput = document.getElementById("wl-code-input");
  const noteInput = document.getElementById("wl-note-input");
  const code = (codeInput.value || "").trim();
  const note = (noteInput.value || "").trim();
  if (!code) {
    showToast("请输入 6 位 A 股 ETF 代码");
    return;
  }
  const btn = document.getElementById("btn-wl-add");
  btn.disabled = true;
  btn.textContent = "校验中...";
  try {
    const res = await fetch("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, note }),
    });
    const d = await res.json();
    if (!res.ok) {
      showToast(d.detail || "添加自选失败");
      return;
    }
    state.watchlist = d.items || [];
    codeInput.value = "";
    noteInput.value = "";
    renderWatchlistChips();
    showToast(`已添加自选 ${d.added.code} ${d.added.name}，正在加载实时K线与行情`);
    await Promise.all([loadRealtime(true), loadEod()]);
    selectKlineEtf(d.added.code, state.klinePeriod);
  } catch (err) {
    showToast("添加自选请求异常");
  } finally {
    btn.disabled = false;
    btn.textContent = "+ 添加自选";
  }
}

async function removeWatchlistCode(code) {
  try {
    const res = await fetch(`/api/watchlist/${encodeURIComponent(code)}`, { method: "DELETE" });
    if (!res.ok) return;
    const d = await res.json();
    state.watchlist = d.items || [];
    renderWatchlistChips();
    showToast(`已将 ${code} 移出自选`);
    await Promise.all([loadRealtime(true), loadEod()]);
  } catch (err) {
    console.error(err);
  }
}

/* ---------- Real-time K-Line Candlestick Chart + Buy/Sell Markers ---------- */
function selectKlineEtf(code, period = null) {
  if (!code) return;
  state.klineCode = code;
  if (period) {
    state.klinePeriod = period;
    document.querySelectorAll("#kline-period-pills .filter-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.period === period);
    });
  }
  loadKline(state.klineCode, state.klinePeriod);
}

async function loadKline(code, period = "5m") {
  if (!code) return;
  const strip = document.getElementById("kline-quote-strip");
  if (strip) strip.textContent = `正在加载 ${code} (${period}) 实时 K 线与买卖点...`;
  try {
    const res = await fetch(`/api/kline?code=${encodeURIComponent(code)}&period=${encodeURIComponent(period)}`);
    if (!res.ok) throw new Error("kline fetch failed");
    const payload = await res.json();
    renderKlinePanel(payload);
  } catch (err) {
    console.error(err);
    if (strip) strip.textContent = `加载 ${code} K 线失败，请稍后重试。`;
  }
}

function renderKlinePanel(data) {
  const ph = data.phase_info || {};
  const q = data.live_quote || {};
  const bars = data.bars || [];
  const markers = data.markers || [];

  document.getElementById("kline-title").textContent = `${data.code} ${data.name} — 实时 K 线与买卖点`;
  const pBadge = document.getElementById("kline-phase-badge");
  pBadge.textContent = `${ph.phase_zh || "--"}${ph.is_custom ? " · 自选" : ""}`;
  pBadge.className = `pill ${phaseBadgeClass(ph.phase)}`;
  document.getElementById("kline-phase-reasons").textContent =
    `${(ph.reasons || []).join(" · ") || ph.t_guidance || ""} ｜ ${ph.t_guidance || ""}`;

  // Update quote strip
  const strip = document.getElementById("kline-quote-strip");
  const premText = q.premium_pct !== null && q.premium_pct !== undefined ? fmtSigned(q.premium_pct, 2, "%") : "--";
  strip.innerHTML = `
    <span>现价 <strong class="${dirClass(q.pct_chg)}">${fmtNum(q.price, 3)} (${fmtSigned(q.pct_chg, 2, "%")})</strong></span>
    <span>实时VWAP <strong>${fmtNum(q.vwap, 3)}</strong> (${fmtSigned(q.vwap_dev_pct, 2, "%")})</span>
    <span>IOPV <strong>${q.iopv ? fmtNum(q.iopv, 3) : "--"}</strong> (折溢价 <strong class="${dirClass(q.premium_pct)}">${premText}</strong>)</span>
    <span>买一/卖一 <strong>${fmtNum(q.bid1, 3)} / ${fmtNum(q.ask1, 3)}</strong> (${fmtNum(q.spread_bps, 1)} bps)</span>
    <span>本图买卖点 <strong>${markers.length} 个</strong></span>
    <span class="muted">更新 ${escapeHtml(q.update_time || "--")}</span>`;

  // Render marker summary chips below chart
  const mBox = document.getElementById("kline-markers-strip");
  if (!markers.length) {
    mBox.innerHTML = `<span class="section-sub">当前窗口内暂无触发买卖点（等待价格触及 VWAP 动态带 / 早盘缺口 / 主升波段触发条件）。</span>`;
  } else {
    mBox.innerHTML = [...markers]
      .reverse()
      .slice(0, 10)
      .map((m) => {
        const isBuy = m.kind === "buy" || m.kind === "live_buy" || m.kind === "exit_buy";
        const cls = m.kind.startsWith("exit") ? "pill-origin" : isBuy ? "pill-buy" : "pill-sell";
        return `<span class="marker-chip" title="${escapeHtml(m.detail)}">
          <span class="pill ${cls}">${escapeHtml(m.label)}</span>
          <span>${escapeHtml(m.ts.slice(5, 16))}</span>
          <strong>${fmtNum(m.price, 3)}</strong>
          <span class="muted">${escapeHtml(m.strategy)}</span>
        </span>`;
      })
      .join("");
  }

  renderKlineChart(data);
}

function renderKlineChart(data) {
  const el = document.getElementById("chart-live-kline");
  if (!el || typeof echarts === "undefined") return;
  const bars = data.bars || [];
  if (!bars.length) return;
  if (!state.charts.kline) state.charts.kline = echarts.init(el);

  const isDaily = data.period === "daily";
  const xs = bars.map((b) => (isDaily ? b.ts : b.ts.slice(5, 16)));
  const tsToX = new Map(bars.map((b, i) => [b.ts, xs[i]]));
  // ECharts candlestick data format: [open, close, lowest, highest]
  const ohlc = bars.map((b) => [b.open, b.close, b.low, b.high]);
  const vols = bars.map((b) => ({
    value: b.volume,
    itemStyle: { color: b.close >= b.open ? "rgba(196,49,49,0.55)" : "rgba(18,124,86,0.55)" },
  }));

  // Map markers to ECharts markPoints directly onto candlestick series
  const markerLookup = {};
  const markPoints = (data.markers || [])
    .filter((m) => tsToX.has(m.ts))
    .map((m) => {
      const xLabel = tsToX.get(m.ts);
      markerLookup[xLabel] = (markerLookup[xLabel] || []).concat(m.detail);
      const isBuy = m.kind === "buy" || m.kind === "live_buy";
      const isSell = m.kind === "sell" || m.kind === "live_sell";
      const bg = isBuy ? "#c43131" : isSell ? "#127c56" : "#1b365d";
      const yOffset = isBuy || m.kind === "exit_buy" ? 16 : -16;
      return {
        name: m.label,
        coord: [xLabel, m.price],
        value: m.label,
        symbol: "roundRect",
        symbolSize: [Math.max(40, m.label.length * 13 + 10), 20],
        symbolOffset: [0, yOffset],
        itemStyle: { color: bg, borderColor: "#ffffff", borderWidth: 1 },
        label: { color: "#ffffff", fontSize: 10.5, fontWeight: 700, fontFamily: "Noto Sans SC" },
        tooltip: { formatter: () => escapeHtml(m.detail) },
      };
    });

  const overlaySeries = isDaily
    ? [
        { name: "EMA5", type: "line", data: bars.map((b) => b.ema5), showSymbol: false, itemStyle: { color: "#b45309" }, lineStyle: { width: 1.3, color: "#b45309" } },
        { name: "EMA20", type: "line", data: bars.map((b) => b.ema20), showSymbol: false, itemStyle: { color: "#1b365d" }, lineStyle: { width: 1.7, color: "#1b365d" } },
        { name: "EMA60", type: "line", data: bars.map((b) => b.ema60), showSymbol: false, itemStyle: { color: "#5c6f82" }, lineStyle: { width: 1.5, type: "dashed", color: "#5c6f82" } },
      ]
    : [
        { name: "VWAP均价", type: "line", data: bars.map((b) => b.vwap), showSymbol: false, itemStyle: { color: "#1b365d" }, lineStyle: { width: 2.0, color: "#1b365d" } },
        { name: "做T上轨", type: "line", data: bars.map((b) => b.vwap_upper), showSymbol: false, itemStyle: { color: "#127c56" }, lineStyle: { width: 1.1, type: "dashed", color: "rgba(18,124,86,0.65)" } },
        { name: "做T下轨", type: "line", data: bars.map((b) => b.vwap_lower), showSymbol: false, itemStyle: { color: "#c43131" }, lineStyle: { width: 1.1, type: "dashed", color: "rgba(196,49,49,0.65)" } },
      ];

  const defaultStartPct = bars.length > 90 ? Math.max(0, Math.round((1 - 85 / bars.length) * 100)) : 0;

  state.charts.kline.setOption(
    {
      animation: false,
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        formatter: (params) => {
          if (!params || !params.length) return "";
          const x = params[0].axisValue;
          const idx = params[0].dataIndex;
          const b = bars[idx];
          if (!b) return x;
          let html = `<div style="font-family:IBM Plex Mono,monospace;font-size:12px;">
            <strong>${escapeHtml(b.ts)}</strong><br/>
            开 ${b.open.toFixed(4)} &nbsp; 高 ${b.high.toFixed(4)}<br/>
            低 ${b.low.toFixed(4)} &nbsp; 收 <strong>${b.close.toFixed(4)}</strong><br/>`;
          if (!isDaily && b.vwap) {
            html += `VWAP ${b.vwap.toFixed(4)} (偏离 ${((b.close / b.vwap - 1) * 100).toFixed(2)}%)<br/>`;
          } else if (isDaily && b.ema20) {
            html += `EMA5 ${fmtNum(b.ema5, 3)} / EMA20 ${fmtNum(b.ema20, 3)} / EMA60 ${fmtNum(b.ema60, 3)}<br/>`;
          }
          if (markerLookup[x]) {
            html += `<div style="margin-top:4px;padding-top:4px;border-top:1px solid #ddd;color:#c43131;font-family:Noto Sans SC,sans-serif;">
              ${markerLookup[x].map(escapeHtml).join("<br/>")}
            </div>`;
          }
          html += `</div>`;
          return html;
        },
      },
      legend: { top: 0, right: 12, textStyle: { fontSize: 11.5 } },
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      grid: [
        { left: 62, right: 26, top: 34, height: "58%" },
        { left: 62, right: 26, top: "73%", height: "14%" },
      ],
      xAxis: [
        { type: "category", data: xs, boundaryGap: true, axisLine: { lineStyle: { color: "#cfc8ba" } }, axisLabel: { show: false } },
        { type: "category", gridIndex: 1, data: xs, boundaryGap: true, axisLine: { lineStyle: { color: "#cfc8ba" } }, axisLabel: { fontSize: 10.5 } },
      ],
      yAxis: [
        { scale: true, splitArea: { show: false }, axisLabel: { fontFamily: "IBM Plex Mono", fontSize: 11 }, splitLine: { lineStyle: { color: "#eeeae0" } } },
        { gridIndex: 1, splitNumber: 2, axisLabel: { show: false }, axisLine: { show: false }, splitLine: { show: false } },
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1], start: defaultStartPct, end: 100 },
        { type: "slider", xAxisIndex: [0, 1], bottom: 2, height: 18, start: defaultStartPct, end: 100 },
      ],
      series: [
        {
          name: "K线",
          type: "candlestick",
          data: ohlc,
          itemStyle: {
            color: "#c43131",
            color0: "#127c56",
            borderColor: "#c43131",
            borderColor0: "#127c56",
          },
          markPoint: { data: markPoints },
        },
        ...overlaySeries,
        {
          name: "成交量",
          type: "bar",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: vols,
        },
      ],
    },
    true
  );
}

/* ---------- Tab 2: Live Intraday T Radar ---------- */
function renderRealtime(rt) {
  if (!rt) return;
  document.getElementById("realtime-fetched-at").textContent = `行情刷新：${rt.fetched_at} ｜ ${rt.source}`;
  const alerts = rt.live_alerts || [];
  document.getElementById("badge-live-count").textContent = String(alerts.length);

  document.getElementById("intraday-filter-summary").textContent =
    `${rt.filter_rule || ""} — 当前已入选 ${rt.eligible_count || 0} 只（含自选 ${rt.custom_count || 0} 只），已自动屏蔽弱势下跌 ${rt.filtered_out_count || 0} 只。`;

  const alertBox = document.getElementById("live-alerts-container");
  if (!alerts.length) {
    alertBox.innerHTML = `<div class="empty-state">当前「主升段 / 蓄势整理 / 自选」标的中暂无极端盘中错配信号，耐心等待高胜率击球点。</div>`;
  } else {
    alertBox.innerHTML = alerts
      .map((a) => {
        const isSell = a.action_badge.includes("倒T");
        const pillCls = isSell ? "pill-sell" : "pill-buy";
        return `
          <div class="alert-item ${isSell ? "alert-sell" : ""}" style="cursor:pointer;" data-kline-code="${escapeHtml(a.code)}" data-price="${a.price}">
            <div class="alert-head">
              <span class="alert-code">${escapeHtml(a.code)} ${escapeHtml(a.name)} <span class="pill pill-neutral">${escapeHtml(a.phase_zh || "")}</span></span>
              <span class="pill ${pillCls}">${escapeHtml(a.action_badge)}</span>
            </div>
            <div class="alert-body">${a.signals.map(escapeHtml).join("<br/>")}</div>
            <div class="alert-foot">
              <span>现价 ${fmtNum(a.price, 3)}</span>
              <span>VWAP ${fmtNum(a.vwap, 3)}</span>
              <span>建议 ${a.tranche_shares}份 (佣金¥${fmtNum(a.est_rt_fee_rmb, 2)})</span>
            </div>
          </div>`;
      })
      .join("");

    alertBox.querySelectorAll(".alert-item").forEach((card) => {
      card.addEventListener("click", () => {
        const code = card.dataset.klineCode;
        document.getElementById("calc-price").value = Number(card.dataset.price).toFixed(3);
        runCalculator();
        selectKlineEtf(code, state.klinePeriod);
        document.getElementById("kline-panel").scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  }

  let rows = [...(rt.etfs || [])];
  if (state.rtFilterMode === "ELIGIBLE") {
    rows = rows.filter((r) => r.eligible_for_intraday_t);
  }

  // Pick initial K-line ETF automatically once realtime data loads
  if (!state.klineCode && rows.length) {
    state.klineCode = rows[0].code;
    loadKline(state.klineCode, state.klinePeriod);
  }

  const tbody = document.getElementById("realtime-tbody");
  tbody.innerHTML = rows
    .map((r) => {
      const badgeCls =
        r.action_badge === "正T买"
          ? "pill-buy"
          : r.action_badge === "倒T卖"
          ? "pill-sell"
          : r.action_badge.includes("观察")
          ? "pill-watch"
          : "pill-neutral";
      const premHtml =
        r.premium_pct !== null && r.premium_pct !== undefined
          ? `${fmtNum(r.iopv, 3)} <span class="${dirClass(r.premium_pct)}">(${fmtSigned(r.premium_pct, 2, "%")})</span>`
          : `<span class="muted">--</span>`;
      const leadHtml =
        r.leadlag_gap_pct !== null && r.leadlag_gap_pct !== undefined
          ? `<span title="${escapeHtml(r.leaders_detail)}">${fmtSigned(r.leader_avg_pct, 2, "%")} / <strong class="${dirClass(r.leadlag_gap_pct)}">${fmtSigned(r.leadlag_gap_pct, 2, "%")}</strong></span>`
          : `<span class="muted">--</span>`;
      const selCls = r.code === state.klineCode ? "selected-row" : "";
      const filtCls = r.eligible_for_intraday_t ? "" : "row-filtered";
      return `
        <tr class="clickable ${selCls} ${filtCls}" data-code="${escapeHtml(r.code)}" data-price="${r.price}" title="点击查看 ${r.code} 实时K线与买卖点，并带入20万计算器">
          <td><strong>${escapeHtml(r.code)}</strong> ${escapeHtml(r.name)} ${r.is_custom ? '<span class="pill pill-origin">自选</span>' : ""}</td>
          <td class="wrap-cell" title="${escapeHtml((r.phase_reasons || []).join(' · '))}">
            <span class="pill ${phaseBadgeClass(r.phase)}">${escapeHtml(r.phase_zh)}</span>
          </td>
          <td class="r num">${fmtNum(r.price, 3)}</td>
          <td class="r num ${dirClass(r.pct_chg)}">${fmtSigned(r.pct_chg, 2, "%")}</td>
          <td class="r num ${dirClass(r.open_gap_pct)}">${fmtSigned(r.open_gap_pct, 2, "%")}</td>
          <td class="r num">${fmtNum(r.vwap, 3)} <span class="${dirClass(r.vwap_dev_pct)}">(${fmtSigned(r.vwap_dev_pct, 2, "%")})</span></td>
          <td class="r num">${premHtml}</td>
          <td class="r num">${leadHtml}</td>
          <td class="r num">${fmtNum(r.amount_yi, 2)}</td>
          <td class="r num">${r.tranche_shares}份 (¥${fmtNum(r.est_rt_fee_rmb, 2)})</td>
          <td><span class="pill ${badgeCls}">${escapeHtml(r.action_badge)}</span></td>
        </tr>`;
    })
    .join("");

  tbody.querySelectorAll("tr.clickable").forEach((tr) => {
    tr.addEventListener("click", () => {
      const code = tr.dataset.code;
      document.getElementById("calc-price").value = Number(tr.dataset.price).toFixed(3);
      runCalculator();
      selectKlineEtf(code, state.klinePeriod);
      renderRealtime(state.realtime);
      showToast(`已切换 ${code} 实时K线与买卖点，现价已带入计算器`);
    });
  });
}

/* ---------- Instant 200k Position Calculator ---------- */
function calcBucket(price, budget, commRate) {
  const shares = Math.floor(Math.floor(budget / price) / 100) * 100;
  const notional = shares * price;
  const rtFee = notional * commRate * 2.0;
  return { shares, lots: Math.floor(shares / 100), notional_rmb: notional, est_rt_commission_rmb: rtFee };
}

function runCalculator() {
  const price = parseFloat(document.getElementById("calc-price").value || "1.5");
  const capital = parseFloat(document.getElementById("calc-capital").value || "200000");
  const comm = parseFloat(document.getElementById("calc-comm").value || "0.5");
  const slip = parseFloat(document.getElementById("calc-slip").value || "5");
  const base = parseInt(document.getElementById("calc-base").value || "0", 10);
  if (!(price > 0) || !(capital > 0)) return;

  const commRate = comm / 10000.0;
  const core = calcBucket(price, capital * 0.25, commRate);
  const swing = calcBucket(price, capital * 0.15, commRate);
  const intraday = calcBucket(price, capital * 0.10, commRate);

  const rtCostBps = 2.0 * comm + 2.0 * slip;
  const breakevenPct = rtCostBps / 100.0;
  const breakevenPriceDiff = price * (rtCostBps / 10000.0);
  const maxT1Shares = base > 0 ? Math.min(intraday.shares, Math.floor(base / 100) * 100) : intraday.shares;

  document.getElementById("calc-result-box").innerHTML = `
    <div class="mini-kpi">
      <span class="lbl">核心主升仓建议 (单只25%)</span>
      <span class="val">${core.shares.toLocaleString()}份 (${core.lots}手)</span>
      <span class="lbl mono">市值 ${fmtRmb(core.notional_rmb)} · 双边佣金 ¥${fmtNum(core.est_rt_commission_rmb, 2)}</span>
    </div>
    <div class="mini-kpi">
      <span class="lbl">高胜率波段T仓 (单只15%)</span>
      <span class="val">${swing.shares.toLocaleString()}份 (${swing.lots}手)</span>
      <span class="lbl mono">市值 ${fmtRmb(swing.notional_rmb)} · 双边佣金 ¥${fmtNum(swing.est_rt_commission_rmb, 2)}</span>
    </div>
    <div class="mini-kpi">
      <span class="lbl">日内T单笔上限 (受T+1底仓约束)</span>
      <span class="val up">${maxT1Shares.toLocaleString()}份</span>
      <span class="lbl mono">标准2万T双边佣金仅 ¥${fmtNum(intraday.est_rt_commission_rmb, 2)}</span>
    </div>
    <div class="mini-kpi">
      <span class="lbl">单笔日内T保本价差 (含佣金+滑点)</span>
      <span class="val warn">${fmtNum(breakevenPriceDiff, 4)}元 (${fmtNum(breakevenPct, 3)}%)</span>
      <span class="lbl mono">双边总成本 ${fmtNum(rtCostBps, 1)} bps · 14:50强归位</span>
    </div>`;
}

/* ---------- Tab 3: EOD Scanner ---------- */
function renderEodScanner(eod) {
  if (!eod) return;
  const ps = eod.phase_summary || {};
  document.getElementById("eod-generated-at").textContent =
    `收盘扫描：${eod.generated_at} ｜ 主升 ${ps.main_uptrend_count || 0} 只 · 蓄势整理 ${ps.pre_consolidation_count || 0} 只 · 弱势屏蔽 ${ps.weak_filtered_count || 0} 只`;
  const alerts = eod.active_alerts || [];
  document.getElementById("badge-eod-count").textContent = String(alerts.length);

  const alertBox = document.getElementById("eod-alerts-container");
  if (!alerts.length) {
    alertBox.innerHTML = `<div class="empty-state">最新收盘日无强制触发信号，请结合下方主升段 R² 排名、份额异动与主力吸筹提前加入观察池。</div>`;
  } else {
    alertBox.innerHTML = alerts
      .map(
        (a) => `
        <div class="alert-item" style="cursor:pointer;" data-daily-kline="${escapeHtml(a.code)}">
          <div class="alert-head">
            <span class="alert-code">${escapeHtml(a.code)} ${escapeHtml(a.name)}</span>
            <span class="pill pill-buy">${escapeHtml(a.type)} · ${escapeHtml(a.signal)}</span>
          </div>
          <div class="alert-body">${escapeHtml(a.action)}</div>
          <div class="alert-foot">
            <span>参考价 ${fmtNum(a.ref_price, 3)}</span>
            <span class="up">目标 ${fmtNum(a.target_price, 3)}</span>
            <span class="down">止损 ${fmtNum(a.stop_price, 3)}</span>
            <span>建议 ${a.suggested_shares}份</span>
          </div>
        </div>`
      )
      .join("");
    alertBox.querySelectorAll(".alert-item").forEach((el) => {
      el.addEventListener("click", () => {
        switchTab("realtime");
        selectKlineEtf(el.dataset.dailyKline, "daily");
      });
    });
  }

  document.getElementById("uptrend-tbody").innerHTML = (eod.uptrend_board || [])
    .map((r) => {
      const trigHtml = r.triggers.length
        ? r.triggers.map((t) => `<span class="pill pill-buy">${escapeHtml(t)}</span>`).join(" ")
        : `<span class="muted">--</span>`;
      return `
        <tr class="clickable" data-code="${escapeHtml(r.code)}" title="点击查看 ${r.code} 日线K线与主升/波段买卖点">
          <td><strong>${escapeHtml(r.code)}</strong> ${escapeHtml(r.name)} ${r.is_custom ? '<span class="pill pill-origin">自选</span>' : ""}</td>
          <td><span class="pill ${phaseBadgeClass(r.phase)}">${escapeHtml(r.trend_state)}</span></td>
          <td class="r num">${fmtNum(r.close, 3)}</td>
          <td class="r num ${dirClass(r.r2_score)}">${fmtNum(r.r2_score, 1)}</td>
          <td class="r num ${dirClass(r.bias20_pct)}">${fmtSigned(r.bias20_pct, 2, "%")}</td>
          <td class="r num ${dirClass(r.flow_5d_pct)}">${r.flow_5d_pct !== null ? fmtSigned(r.flow_5d_pct, 2, "%") : "--"}</td>
          <td class="r num ${dirClass(r.flow_15d_pct)}">${r.flow_15d_pct !== null ? fmtSigned(r.flow_15d_pct, 2, "%") : "--"}</td>
          <td class="r num ${dirClass(r.smart_accum_15d_pct)}">${fmtSigned(r.smart_accum_15d_pct, 2, "%")}</td>
          <td class="r num"><span class="up">${fmtNum(r.target_ref, 3)}</span> / <span class="down">${fmtNum(r.stop_ref, 3)}</span></td>
          <td class="wrap-cell">${trigHtml}</td>
        </tr>`;
    })
    .join("");

  document.getElementById("swing-tbody").innerHTML = (eod.swing_board || [])
    .map((r) => {
      const trigHtml = r.triggers.length
        ? r.triggers.map((t) => `<span class="pill pill-buy">${escapeHtml(t)}</span>`).join(" ")
        : `<span class="muted">--</span>`;
      return `
        <tr class="clickable" data-code="${escapeHtml(r.code)}" title="点击查看 ${r.code} 日线K线与波段T买卖点">
          <td><strong>${escapeHtml(r.code)}</strong> ${escapeHtml(r.name)} ${r.is_custom ? '<span class="pill pill-origin">自选</span>' : ""}</td>
          <td class="r num">${fmtNum(r.close, 3)}</td>
          <td class="r num ${r.rsi2 < 15 ? "up" : ""}">${fmtNum(r.rsi2, 1)}</td>
          <td class="r num ${r.crsi < 24 ? "up" : ""}">${fmtNum(r.crsi, 1)}</td>
          <td class="r num ${dirClass(r.streak)}">${r.streak > 0 ? `+${r.streak}阳` : r.streak < 0 ? `${r.streak}阴` : "0"}</td>
          <td class="r num ${dirClass(r.dist_ema5_atr)}">${fmtSigned(r.dist_ema5_atr, 2)}</td>
          <td class="r num ${dirClass(r.smart_accum_10d_pct)}">${fmtSigned(r.smart_accum_10d_pct, 2, "%")}</td>
          <td class="r num"><span class="up">${fmtNum(r.quick_target_ema5, 3)}</span> / <span class="down">${fmtNum(r.hard_stop_ref, 3)}</span></td>
          <td class="wrap-cell">${trigHtml}</td>
        </tr>`;
    })
    .join("");

  ["uptrend-tbody", "swing-tbody"].forEach((id) => {
    document.getElementById(id).querySelectorAll("tr.clickable").forEach((tr) => {
      tr.addEventListener("click", () => {
        switchTab("realtime");
        selectKlineEtf(tr.dataset.code, "daily");
        document.getElementById("kline-panel").scrollIntoView({ behavior: "smooth", block: "start" });
      });
    });
  });

  // Universe profile table in Tab 5
  document.getElementById("universe-tbody").innerHTML = (eod.universe_profile || [])
    .map((u) => {
      const roleCls = u.recommended_role.includes("主升")
        ? "pill-buy"
        : u.recommended_role.includes("日内T")
        ? "pill-origin"
        : "pill-neutral";
      return `
        <tr>
          <td><strong>${escapeHtml(u.code)}</strong> ${escapeHtml(u.name)}</td>
          <td>${escapeHtml(u.category)}</td>
          <td class="r num">${fmtNum(u.close, 3)}</td>
          <td class="r num ${dirClass(u.ret_5d_pct)}">${fmtSigned(u.ret_5d_pct, 2, "%")}</td>
          <td class="r num ${dirClass(u.ret_20d_pct)}">${fmtSigned(u.ret_20d_pct, 2, "%")}</td>
          <td class="r num">${fmtNum(u.avg_amount_20d_yi, 2)}</td>
          <td class="r num">${fmtNum(u.atr20_pct, 2)}%</td>
          <td class="r num">${fmtNum(u.efficiency_ratio, 3)}</td>
          <td class="r num ${u.variance_ratio < 0.98 ? "up" : ""}">${fmtNum(u.variance_ratio, 3)}</td>
          <td class="r num ${dirClass(u.r2_momentum_score)}">${fmtNum(u.r2_momentum_score, 1)}</td>
          <td><span class="pill ${roleCls}">${escapeHtml(u.recommended_role)}</span></td>
        </tr>`;
    })
    .join("");
}

/* ---------- Tab 4: Leaderboard & Stress Test ---------- */
function findStrategyDetail(name) {
  if (!state.benchmark) return null;
  for (const grp of ["main_uptrend", "swing_t", "intraday_t"]) {
    if (state.benchmark[grp] && state.benchmark[grp][name]) {
      return state.benchmark[grp][name];
    }
  }
  return null;
}

function renderLeaderboard() {
  if (!state.benchmark) return;
  let rows = [...(state.benchmark.leaderboard || [])];
  if (state.selectedCategory !== "ALL") {
    rows = rows.filter((r) => r.category === state.selectedCategory);
  }
  const sortKey = state.selectedSort;
  rows.sort((a, b) => Number(b[sortKey] || 0) - Number(a[sortKey] || 0));

  if (!state.selectedStrategy && rows.length) {
    state.selectedStrategy = rows[0].strategy;
  }

  const tbody = document.getElementById("leaderboard-tbody");
  tbody.innerHTML = rows
    .map((r) => {
      const sel = r.strategy === state.selectedStrategy ? "selected-row" : "";
      const wrCls = r.win_rate_pct >= 62 ? "up" : r.win_rate_pct < 48 ? "down" : "";
      return `
        <tr class="clickable ${sel}" data-strategy="${escapeHtml(r.strategy)}">
          <td><span class="pill pill-neutral">${escapeHtml(r.category)}</span></td>
          <td><span class="pill pill-origin">${escapeHtml(r.origin)}</span></td>
          <td class="wrap-cell"><strong>${escapeHtml(r.title)}</strong></td>
          <td class="mono muted">${escapeHtml(r.window)}</td>
          <td class="r num ${wrCls}"><strong>${fmtNum(r.win_rate_pct, 1)}%</strong></td>
          <td class="r num">${fmtNum(r.wilson_ci_low_pct, 1)}%</td>
          <td class="r num">${r.num_trades}</td>
          <td class="r num ${r.profit_factor >= 1.3 ? "up" : r.profit_factor < 1 ? "down" : ""}">${fmtNum(r.profit_factor, 2)}</td>
          <td class="r num ${dirClass(r.expectancy_pct)}">${fmtSigned(r.expectancy_pct, 3, "%")}</td>
          <td class="r num ${dirClass(r.total_net_pnl_rmb)}">${fmtSigned(r.total_net_pnl_rmb, 0)}</td>
          <td class="r num down">${fmtNum(r.max_drawdown_pct, 1)}%</td>
          <td class="r num"><strong>${fmtNum(r.quality_score, 1)}</strong></td>
        </tr>`;
    })
    .join("");

  tbody.querySelectorAll("tr.clickable").forEach((tr) => {
    tr.addEventListener("click", () => {
      state.selectedStrategy = tr.dataset.strategy;
      renderLeaderboard();
      renderStrategyDetail(state.selectedStrategy);
    });
  });

  if (state.selectedStrategy) renderStrategyDetail(state.selectedStrategy);
  renderSlippageStressChart(state.benchmark.slippage_stress || {});
}

function renderStrategyDetail(strategyName) {
  const detail = findStrategyDetail(strategyName);
  if (!detail) return;
  const meta = detail.meta || {};
  document.getElementById("detail-strategy-title").textContent = `${meta.title || strategyName} — 净值曲线`;
  document.getElementById("detail-strategy-desc").textContent = meta.summary || "";
  document.getElementById("detail-trades-title").textContent = `${meta.title || strategyName} — 最近 20 笔逐笔成交`;

  const el = document.getElementById("chart-strategy-detail");
  if (el && typeof echarts !== "undefined") {
    if (!state.charts.detail) state.charts.detail = echarts.init(el);
    const curve = detail.equity_curve || [];
    state.charts.detail.setOption({
      tooltip: { trigger: "axis" },
      grid: { left: 68, right: 32, top: 22, bottom: 30 },
      xAxis: { type: "category", data: curve.map((p) => p.date), axisLine: { lineStyle: { color: "#cfc8ba" } } },
      yAxis: {
        type: "value",
        scale: true,
        axisLabel: { formatter: (v) => `¥${(v / 10000).toFixed(2)}万`, fontFamily: "IBM Plex Mono" },
        splitLine: { lineStyle: { color: "#eeeae0" } },
      },
      series: [
        {
          name: "账户净值",
          type: "line",
          data: curve.map((p) => p.equity),
          showSymbol: false,
          itemStyle: { color: "#1b365d" },
          lineStyle: { width: 2.2, color: "#1b365d" },
          areaStyle: { color: "rgba(27,54,93,0.07)" },
        },
      ],
    });
  }

  const trades = [...(detail.recent_trades || [])].reverse();
  const tbody = document.getElementById("detail-trades-tbody");
  if (!trades.length) {
    tbody.innerHTML = `<tr><td colspan="11" class="muted" style="text-align:center;padding:18px;">该区间暂无成交记录</td></tr>`;
    return;
  }
  const dirLabel = { long: "波段/主升做多", pos_t: "日内正T(先买后卖)", rev_t: "日内倒T(先卖后买)" };
  tbody.innerHTML = trades
    .map(
      (t) => `
      <tr>
        <td><strong>${escapeHtml(t.symbol)}</strong></td>
        <td>${escapeHtml(dirLabel[t.direction] || t.direction)}</td>
        <td class="mono">${escapeHtml(t.entry_time)}</td>
        <td class="mono">${escapeHtml(t.exit_time)}</td>
        <td class="r num">${Number(t.shares).toLocaleString()}</td>
        <td class="r num">${fmtNum(t.entry_price, 4)}</td>
        <td class="r num">${fmtNum(t.exit_price, 4)}</td>
        <td class="r num muted">¥${fmtNum(t.commission, 2)}</td>
        <td class="r num ${dirClass(t.net_pnl)}"><strong>${fmtSigned(t.net_pnl, 2)}</strong></td>
        <td class="r num ${dirClass(t.return_pct)}">${fmtSigned(t.return_pct, 2, "%")}</td>
        <td class="muted">${escapeHtml(t.exit_reason)}</td>
      </tr>`
    )
    .join("");
}

function renderSlippageStressChart(stressMap) {
  const el = document.getElementById("chart-slippage-stress");
  if (!el || typeof echarts === "undefined") return;
  const names = Object.keys(stressMap);
  if (!names.length) return;

  if (!state.charts.stress) state.charts.stress = echarts.init(el);
  const bpsLabels = ["0 bps", "5 bps", "10 bps", "15 bps"];
  const colors = ["#1b365d", "#c43131", "#127c56", "#a8560a", "#5c6f82"];
  const series = names.map((n, idx) => {
    const det = findStrategyDetail(n);
    const shortName = det && det.meta ? det.meta.title.split("（")[0] : n;
    return {
      name: shortName,
      type: "line",
      smooth: false,
      symbolSize: 7,
      lineStyle: { width: 2.2, color: colors[idx % colors.length] },
      itemStyle: { color: colors[idx % colors.length] },
      data: (stressMap[n] || []).map((r) => r.win_rate_pct),
    };
  });

  state.charts.stress.setOption({
    tooltip: { trigger: "axis", valueFormatter: (v) => `${v}% 胜率` },
    legend: { top: 0, itemGap: 10, textStyle: { fontSize: 11 } },
    grid: { left: 54, right: 20, top: 68, bottom: 28 },
    xAxis: { type: "category", data: bpsLabels, axisLine: { lineStyle: { color: "#cfc8ba" } } },
    yAxis: {
      type: "value",
      name: "胜率%",
      nameGap: 10,
      axisLabel: { formatter: "{value}%", fontFamily: "IBM Plex Mono" },
      splitLine: { lineStyle: { color: "#eeeae0" } },
    },
    series,
  });
}

/* ---------- Tab 5: Archive & Evolution Panel ---------- */
function renderArchiveStatus(st) {
  if (!st) return;
  document.getElementById("archive-kpis").innerHTML = [
    { lbl: "已归档 5m / 1m 交易日", val: `${st.archived_5m_days || 0} / ${st.archived_1m_days || 0} 日`, cls: "up" },
    { lbl: "已归档官方份额天数", val: `${st.archived_share_days || 0} 日`, cls: "" },
    { lbl: "累计审计信号笔数", val: `${st.total_logged_signals || 0} 条`, cls: "" },
    { lbl: "最近归档交易日", val: st.latest_archived_day || "待首次归档", cls: "" },
  ]
    .map((k) => `<div class="alloc-bar-wrap"><div class="mini-kpi"><span class="lbl">${k.lbl}</span><span class="val ${k.cls}">${k.val}</span></div></div>`)
    .join("");

  const evRows = [...(st.evolution_history || [])].reverse();
  const tbody = document.getElementById("evolution-tbody");
  if (!evRows.length) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted" style="text-align:center;padding:16px;">暂无进化记录，点击右上角「归档 + 进化 + 推送仓库」或等待每日 15:25 GitHub Actions 自动生成</td></tr>`;
    return;
  }
  tbody.innerHTML = evRows
    .map(
      (r) => `
      <tr>
        <td class="mono"><strong>${escapeHtml(r.date)}</strong></td>
        <td><span class="pill pill-neutral">${escapeHtml(r.regime)}</span></td>
        <td class="r num">${r.intraday_5m_days}</td>
        <td class="r num">${r.sse_share_days}</td>
        <td class="r num up"><strong>${fmtNum(r.intraday_wr_pct, 1)}%</strong> / ${fmtNum(r.intraday_pf, 2)}</td>
        <td class="r num up"><strong>${fmtNum(r.swing_wr_pct, 1)}%</strong> / ${fmtNum(r.swing_pf, 2)}</td>
        <td class="r num ${dirClass(r.combined_ret_pct)}">${fmtSigned(r.combined_ret_pct, 2, "%")} / <span class="down">${fmtNum(r.combined_max_dd_pct, 1)}%</span></td>
        <td class="r num">${fmtNum(r.combined_sharpe, 2)}</td>
      </tr>`
    )
    .join("");
}

async function loadArchiveStatus() {
  try {
    const res = await fetch("/api/archive/status");
    if (!res.ok) return;
    state.archiveStatus = await res.json();
    renderArchiveStatus(state.archiveStatus);
  } catch (err) {
    console.error(err);
  }
}

async function triggerArchiveRecord(evolve, push, btn) {
  const origText = btn.textContent;
  btn.disabled = true;
  btn.textContent = evolve ? "归档进化中..." : "归档中...";
  showToast(evolve ? "正在执行收盘归档、策略进化回测并同步仓库..." : "正在归档今日 1m/5m、份额与信号快照...", 5000);
  try {
    const res = await fetch(`/api/archive/record?evolve=${evolve}&push=${push}`, { method: "POST" });
    const d = await res.json();
    if (!res.ok) throw new Error(d.detail || "archive failed");
    state.archiveStatus = d.status;
    renderArchiveStatus(state.archiveStatus);
    if (evolve) await loadBenchmark();
    const gitMsg = d.record && d.record.git ? ` ｜ ${d.record.git.message}` : "";
    showToast(`归档完成 (${d.record.trade_day})：5m ${d.record.archived_5m_rows}条 / 1m ${d.record.archived_1m_rows}条${gitMsg}`, 4200);
  } catch (err) {
    showToast("归档执行失败，请查看终端日志");
  } finally {
    btn.disabled = false;
    btn.textContent = origText;
  }
}

/* ---------- Data Loading & Polling ---------- */
async function loadBenchmark() {
  try {
    const res = await fetch("/api/benchmark");
    if (!res.ok) throw new Error("benchmark not ready");
    state.benchmark = await res.json();
    renderOverview(state.benchmark);
    renderLeaderboard();
  } catch (err) {
    showToast("正在等待历史回测数据生成...");
  }
}

async function loadEod() {
  try {
    const res = await fetch("/api/scan/eod");
    if (!res.ok) return;
    state.eod = await res.json();
    renderEodScanner(state.eod);
    if (!state.benchmark && state.eod.regime) renderRegime(state.eod.regime);
  } catch (err) {
    console.error(err);
  }
}

async function loadRealtime(force = false) {
  try {
    const res = await fetch(`/api/scan/realtime?force=${force ? "true" : "false"}`);
    if (!res.ok) return;
    state.realtime = await res.json();
    renderRealtime(state.realtime);
  } catch (err) {
    console.error(err);
  }
}

function setupPolling() {
  const sel = document.getElementById("auto-poll-select");
  const apply = () => {
    clearInterval(state.pollTimer);
    const ms = parseInt(sel.value, 10);
    if (ms > 0) {
      state.pollTimer = setInterval(async () => {
        await loadRealtime(true);
        const rtActive = document.getElementById("tab-realtime").classList.contains("active");
        if (rtActive && state.klineCode && state.klinePeriod !== "daily") {
          loadKline(state.klineCode, state.klinePeriod);
        }
      }, ms);
    }
  };
  sel.addEventListener("change", apply);
  apply();
}

function initInteractions() {
  document.getElementById("btn-refresh-live").addEventListener("click", async () => {
    showToast("正在拉取最新盘中实时行情与 K 线...");
    await loadRealtime(true);
    if (state.klineCode) await loadKline(state.klineCode, state.klinePeriod);
    showToast("实时行情、K线与做T雷达已更新");
  });

  document.getElementById("btn-rerun-bench").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const sbps = document.getElementById("slippage-select").value;
    btn.disabled = true;
    btn.textContent = "回测计算中...";
    showToast(`正在以 ${sbps} bps 单边滑点重跑全策略历史实证回测...`, 5000);
    try {
      const res = await fetch(`/api/benchmark/rerun?slippage_bps=${sbps}`, { method: "POST" });
      if (!res.ok) throw new Error("rerun failed");
      state.benchmark = await res.json();
      renderOverview(state.benchmark);
      renderLeaderboard();
      showToast(`回测完成（${sbps} bps 滑点），排行榜已更新`);
    } catch (err) {
      showToast("重跑回测失败，请查看后台日志");
    } finally {
      btn.disabled = false;
      btn.textContent = "重跑历史回测";
    }
  });

  // Realtime phase eligibility filter pills
  document.querySelectorAll("#rt-filter-pills .filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.rtFilterMode = btn.dataset.mode;
      document.querySelectorAll("#rt-filter-pills .filter-btn").forEach((b) => b.classList.toggle("active", b === btn));
      renderRealtime(state.realtime);
    });
  });

  // Watchlist add
  document.getElementById("btn-wl-add").addEventListener("click", addWatchlistCode);
  document.getElementById("wl-code-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") addWatchlistCode();
  });

  // K-line period switch & refresh
  document.querySelectorAll("#kline-period-pills .filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.period;
      selectKlineEtf(state.klineCode || "512480", p);
    });
  });
  document.getElementById("btn-refresh-kline").addEventListener("click", () => {
    if (state.klineCode) loadKline(state.klineCode, state.klinePeriod);
  });

  // Archive & evolution buttons
  document.getElementById("btn-archive-now").addEventListener("click", (e) =>
    triggerArchiveRecord(false, false, e.currentTarget)
  );
  document.getElementById("btn-archive-evolve-push").addEventListener("click", (e) =>
    triggerArchiveRecord(true, true, e.currentTarget)
  );

  // Leaderboard filters
  document.querySelectorAll("#lb-category-filters .filter-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.selectedCategory = btn.dataset.cat;
      document.querySelectorAll("#lb-category-filters .filter-btn").forEach((b) => b.classList.toggle("active", b === btn));
      state.selectedStrategy = null;
      renderLeaderboard();
    });
  });

  document.getElementById("lb-sort-select").addEventListener("change", (e) => {
    state.selectedSort = e.target.value;
    renderLeaderboard();
  });

  document.getElementById("btn-calc-run").addEventListener("click", runCalculator);
  ["calc-price", "calc-capital", "calc-comm", "calc-slip", "calc-base"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("input", runCalculator);
  });

  window.addEventListener("resize", () => {
    Object.values(state.charts).forEach((ch) => ch && ch.resize());
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  initTabs();
  initInteractions();
  setupPolling();
  runCalculator();
  await Promise.all([loadBenchmark(), loadWatchlist(), loadEod(), loadRealtime(false), loadArchiveStatus()]);
});
