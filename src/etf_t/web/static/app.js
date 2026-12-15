/* Streamlined A-share MACD Intraday T, Dual-Engine Capital Flow & Huijin Position Tracker */
(function () {
  "use strict";

  const state = {
    activeTab: "macd",
    activeCode: "159558",
    timeframe: "5m",
    refreshMs: 5000,         // Supports 0 (pause), 2000 (2s), 5000 (5s), 15000 (15s)
    pollTimer: null,
    inFlight: false,
    tickCounter: 0,
    portfolio: null,
    workbench: null,
    nationalTeam: null,
    marketScan: null,
    marketSort: "pct_20d",
    ntHistMode: "level",     // "level" | "stack"
    multiDayOpen: false,
    charts: {
      kline: null,
      liveFlow: null,
      ntWeight: null,
      ntHist: null,
    },
  };

  const $ = (id) => document.getElementById(id);

  function fmtPct(v, digits = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(digits) + "%";
  }

  function fmtSigned(v, digits = 1, unit = "") {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits }) + unit;
  }

  function fmtNum(v, digits = 2) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return Number(v).toFixed(digits);
  }

  function clsChg(v) {
    if (v === null || v === undefined) return "";
    return Number(v) > 0 ? "up" : Number(v) < 0 ? "down" : "";
  }

  async function apiJson(url, opts = {}) {
    const res = await fetch(url, opts);
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(`HTTP ${res.status}: ${txt}`);
    }
    return res.json();
  }

  function ensureChart(key, domId) {
    const dom = $(domId);
    if (!dom) return null;
    if (!state.charts[key]) {
      state.charts[key] = echarts.init(dom);
      window.addEventListener("resize", () => state.charts[key] && state.charts[key].resize());
    }
    return state.charts[key];
  }

  /* ==================== 2s / 5s / 15s SERIALIZED POLLING LOOP ==================== */
  function setRefreshFreq(ms) {
    state.refreshMs = Number(ms) || 0;
    document.querySelectorAll("#refreshFreqBtns .freq-btn").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.ms) === state.refreshMs);
    });
    if (state.pollTimer) {
      clearTimeout(state.pollTimer);
      state.pollTimer = null;
    }
    if (state.refreshMs <= 0) {
      $("liveDot").className = "live-dot";
      $("liveStatusText").textContent = "已暂停";
      return;
    }
    $("liveDot").className = "live-dot active";
    $("liveStatusText").textContent = `${state.refreshMs / 1000}s 实时`;
    scheduleNextPoll();
  }

  function scheduleNextPoll() {
    if (state.refreshMs <= 0) return;
    if (state.pollTimer) clearTimeout(state.pollTimer);
    state.pollTimer = setTimeout(runLivePollTick, state.refreshMs);
  }

  async function runLivePollTick() {
    if (state.refreshMs <= 0) return;
    if (state.inFlight || document.hidden) {
      scheduleNextPoll();
      return;
    }
    state.inFlight = true;
    state.tickCounter += 1;
    $("liveDot").className = "live-dot busy";
    const t0 = performance.now();
    try {
      if (state.activeTab === "macd") {
        // Every ~15s do a quiet full K-line/MACD refresh; every 2s/5s tick hit ultra-fast live-tick!
        const fullEvery = state.refreshMs <= 2500 ? 8 : state.refreshMs <= 6000 ? 4 : 1;
        if (state.tickCounter % fullEvery === 0) {
          await loadWorkbench(true);
        } else {
          await loadFastLiveTick();
        }
      } else if (state.activeTab === "huijin") {
        const d = await apiJson("/api/national-team/live");
        state.nationalTeam = d;
        renderNationalTeam(d);
      } else if (state.activeTab === "market") {
        const d = await apiJson("/api/market-scan/live");
        state.marketScan = d.sectors || [];
        renderMarketScan();
      }
      const elapsed = Math.round(performance.now() - t0);
      const nowStr = new Date().toTimeString().slice(0, 8);
      $("liveDot").className = "live-dot active";
      $("liveStatusText").textContent = `${state.refreshMs / 1000}s · ${nowStr} · ${elapsed}ms`;
    } catch (err) {
      console.warn("Live poll tick warning:", err);
      $("liveDot").className = "live-dot";
      $("liveStatusText").textContent = "网络重试中";
    } finally {
      state.inFlight = false;
      scheduleNextPoll();
    }
  }

  async function loadFastLiveTick() {
    const code = state.activeCode || "159558";
    const tick = await apiJson(`/api/live-tick/${code}`);
    if (!state.workbench || state.workbench.code !== code) return;

    // Patch header quote, PnL, time/IOPV guards & Dual-Engine capital flow smoothly in-place
    state.workbench.quote = tick.quote;
    state.workbench.position = tick.position;
    state.workbench.iopv_warning = tick.iopv_warning;
    state.workbench.time_guard = tick.time_guard;
    state.workbench.capital_flow = tick.capital_flow;

    renderQuoteStrip(state.workbench);
    renderCapitalFlow(tick.capital_flow);
    patchLastCandleInPlace(tick.quote);
  }

  function patchLastCandleInPlace(q) {
    if (!q || !q.price || !state.workbench?.chart?.candles?.length || !state.charts.kline) return;
    const candles = state.workbench.chart.candles;
    const last = candles[candles.length - 1];
    if (!last) return;
    const p = Number(q.price);
    last[1] = p;
    if (p < last[2]) last[2] = p;
    if (p > last[3]) last[3] = p;
    state.charts.kline.setOption({ series: [{ name: "K线", data: candles }] });
  }

  /* ==================== TAB NAVIGATION ==================== */
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    document.querySelectorAll(".view").forEach((v) => {
      v.classList.toggle("active", v.id === `view-${tab}`);
    });
    if (tab === "macd") {
      setTimeout(() => {
        state.charts.kline && state.charts.kline.resize();
        state.charts.liveFlow && state.charts.liveFlow.resize();
      }, 30);
    } else if (tab === "huijin") {
      if (!state.nationalTeam) {
        loadNationalTeam(false);
      } else {
        setTimeout(() => {
          state.charts.ntWeight && state.charts.ntWeight.resize();
          state.charts.ntHist && state.charts.ntHist.resize();
        }, 30);
      }
    } else if (tab === "market" && !state.marketScan) {
      loadMarketScan(false);
    }
  }

  /* ==================== PORTFOLIO SIDEBAR ==================== */
  async function loadPortfolio() {
    const data = await apiJson("/api/portfolio");
    state.portfolio = data;
    const acct = data.account || {};
    $("acctTotal").textContent = "¥" + Number(acct.total_capital || 200000).toLocaleString("zh-CN");
    $("acctCash").textContent = "¥" + Number(acct.available_cash || 0).toLocaleString("zh-CN");
    $("cashInput").value = Number(acct.available_cash || 0);

    const list = $("portfolioList");
    list.innerHTML = "";
    const items = data.items || [];
    if (items.length && !items.some((x) => x.code === state.activeCode)) {
      state.activeCode = items[0].code;
    }

    items.forEach((it) => {
      const div = document.createElement("div");
      div.className = "wl-card" + (it.code === state.activeCode ? " active" : "");
      const isHeld = Number(it.held_shares || 0) > 0;
      const tagText = isHeld ? `持仓 ${Number(it.held_shares).toLocaleString()}股` : "空仓关注";
      div.innerHTML = `
        <div class="wl-row">
          <span class="wl-name">${it.code} ${it.name}</span>
          <span class="num ${clsChg(it.pct_chg)}">${fmtNum(it.price, 3)} (${fmtPct(it.pct_chg)})</span>
        </div>
        <div class="wl-row" style="margin-top:4px;">
          <span class="wl-tag ${isHeld ? "" : "watch"}">${tagText}</span>
          <span class="muted small num">${isHeld ? `成本 ${fmtNum(it.avg_cost, 3)} · ${fmtPct(it.pnl_pct)}` : `成交 ${fmtNum(it.amount_yi, 2)}亿`}</span>
        </div>
        ${it.note ? `<div class="muted small" style="margin-top:4px;">${it.note}</div>` : ""}
        <div class="wl-actions">
          <button class="btn btn-ghost btn-xs edit-item-btn">编辑股数/成本</button>
          <button class="btn btn-ghost btn-xs del-item-btn">移除</button>
        </div>
      `;
      div.addEventListener("click", (e) => {
        if (e.target.closest("button")) return;
        state.activeCode = it.code;
        renderPortfolioActive();
        loadWorkbench(false);
        if (state.multiDayOpen) loadMultiDayFlow(false);
      });
      div.querySelector(".edit-item-btn").addEventListener("click", (e) => {
        e.stopPropagation();
        openEditForm(it);
      });
      div.querySelector(".del-item-btn").addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!confirm(`确认移除 ${it.code} ${it.name}？`)) return;
        await apiJson(`/api/portfolio/item/${it.code}`, { method: "DELETE" });
        await loadPortfolio();
      });
      list.appendChild(div);
    });
  }

  function renderPortfolioActive() {
    document.querySelectorAll(".wl-card").forEach((el) => {
      const code = el.querySelector(".wl-name")?.textContent?.slice(0, 6);
      el.classList.toggle("active", code === state.activeCode);
    });
  }

  function openEditForm(item) {
    $("portfolioForm").classList.remove("hidden");
    $("pfCode").value = item ? item.code : "";
    $("pfName").value = item ? item.name : "";
    $("pfHeld").value = item ? item.held_shares : 0;
    $("pfSellable").value = item ? item.sellable_shares : 0;
    $("pfCost").value = item ? item.avg_cost : 0;
    $("pfNote").value = item ? item.note || "" : "";
  }

  /* ==================== MACD WORKBENCH + DUAL-ENGINE CAPITAL FLOW ==================== */
  async function loadWorkbench(forceRefresh = false) {
    const code = state.activeCode || "159558";
    const data = await apiJson(
      `/api/workbench/${code}?timeframe=${state.timeframe}&refresh=${forceRefresh ? "true" : "false"}`
    );
    state.workbench = data;
    renderWorkbench(data);
  }

  function renderQuoteStrip(d) {
    const q = d.quote || {};
    const cap = d.capability || {};
    const pos = d.position;

    $("etfTitle").textContent = `${d.code} ${d.name}`;
    $("capBadge").textContent = cap.label || "观察";
    $("etfUpdateMeta").textContent = `行情时间：${q.update_time || "--"} ｜ ${cap.hint || ""}`;

    const priceEl = $("etfPrice");
    const chgEl = $("etfChg");
    priceEl.textContent = q.price ? fmtNum(q.price, 3) : "--";
    chgEl.textContent = fmtPct(q.pct_chg);
    priceEl.className = "big-price num " + clsChg(q.pct_chg);
    chgEl.className = "big-chg num " + clsChg(q.pct_chg);

    $("qmVwap").textContent = q.vwap ? fmtNum(q.vwap, 3) : "--";
    const devEl = $("qmVwapDev");
    devEl.textContent = q.vwap_dev_pct !== undefined ? fmtPct(q.vwap_dev_pct) : "--";
    devEl.className = "num " + clsChg(q.vwap_dev_pct);

    $("qmIopv").textContent = q.iopv ? `${fmtNum(q.iopv, 3)} (${fmtPct(q.premium_pct)})` : "--";
    $("qmIopv").className = "num " + clsChg(q.premium_pct);
    $("qmAmt").textContent = q.amount_rmb ? fmtNum(q.amount_rmb / 1e8, 2) + " 亿" : "--";

    if (pos) {
      const pnlStr = `${pos.pnl_rmb >= 0 ? "+" : ""}¥${Math.round(pos.pnl_rmb).toLocaleString()} (${fmtPct(pos.pnl_pct)})`;
      $("qmPos").textContent = `¥${Math.round(pos.market_value).toLocaleString()} · ${pnlStr}`;
      $("qmPos").className = "num " + clsChg(pos.pnl_rmb);
    } else {
      $("qmPos").textContent = "空仓观察";
      $("qmPos").className = "num muted";
    }

    const tm = d.time_guard || {};
    $("timeGuardBox").innerHTML = `<strong>做T时间窗：</strong>${tm.label || "--"}<div class="muted">${tm.advice || ""}</div>`;

    const iopvBox = $("iopvWarnBox");
    if (d.iopv_warning) {
      iopvBox.classList.remove("hidden");
      iopvBox.innerHTML = `<strong>IOPV折溢价提醒：</strong>${d.iopv_warning}`;
    } else {
      iopvBox.classList.add("hidden");
    }
  }

  function renderWorkbench(d) {
    renderQuoteStrip(d);

    const q = d.quote || {};
    const pos = d.position;
    if (pos) {
      $("calcBaseShares").value = pos.held_shares;
      if (pos.suggested_t_shares > 0) $("calcShares").value = pos.suggested_t_shares;
    }
    if (q.price > 0) {
      $("calcSellPrice").value = (q.price * 1.015).toFixed(3);
      $("calcBuyPrice").value = (q.price * 0.992).toFixed(3);
      recalcTTrade();
    }

    // Action Banner
    const ap = d.action_prompt || {};
    const banner = $("actionBanner");
    banner.className = `alert-banner tone-${ap.tone || "neutral"}`;
    $("actionTitle").textContent = ap.title || "--";
    const ul = $("actionBullets");
    ul.innerHTML = "";
    (ap.bullets || []).forEach((b) => {
      const li = document.createElement("li");
      li.textContent = b;
      ul.appendChild(li);
    });

    // Multi-timeframe MACD table
    const mtfBody = $("mtfTableBody");
    mtfBody.innerHTML = "";
    [["daily", "日线"], ["15m", "15分钟"], ["5m", "5分钟"], ["1m", "1分钟"]].forEach(([k, label]) => {
      const m = (d.mtf_macd || {})[k] || {};
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${label}</strong></td>
        <td>${m.status || "--"}</td>
        <td class="num ${clsChg(m.dif)}">${m.dif !== null && m.dif !== undefined ? Number(m.dif).toFixed(4) : "--"}</td>
        <td class="num ${clsChg(m.macd)}">${m.macd !== null && m.macd !== undefined ? Number(m.macd).toFixed(4) : "--"}</td>
      `;
      mtfBody.appendChild(tr);
    });

    const tg = d.trend_guard || {};
    $("trendGuardBox").className = "guard-box" + (tg.active ? " warn" : "");
    $("trendGuardBox").innerHTML = `<strong>开盘30m趋势开关：</strong>${tg.label || "--"}<div class="muted">${tg.detail || ""}</div>`;

    const kl = d.key_levels || {};
    const levelItems = [
      ["昨收", kl.prev_close],
      ["昨高 / 昨低", kl.prev_high && kl.prev_low ? `${fmtNum(kl.prev_high, 3)} / ${fmtNum(kl.prev_low, 3)}` : "--"],
      ["MA5", kl.ma5],
      ["MA10", kl.ma10],
      ["MA20", kl.ma20],
      ["20日高 / 低", kl.high_20d && kl.low_20d ? `${fmtNum(kl.high_20d, 3)} / ${fmtNum(kl.low_20d, 3)}` : "--"],
    ];
    $("keyLevelsGrid").innerHTML = levelItems
      .map(([k, v]) => `<div class="level-pill"><span class="muted">${k}</span><strong class="num">${typeof v === "number" ? fmtNum(v, 3) : v || "--"}</strong></div>`)
      .join("");

    const leaders = d.leaders || [];
    $("leadersList").innerHTML = leaders.length
      ? leaders
          .map((l) => `<div class="leader-item"><span>${l.name} <span class="muted small">${l.code}</span></span><span class="num ${clsChg(l.pct_chg)}">${fmtPct(l.pct_chg)}</span></div>`)
          .join("")
      : `<div class="muted small">暂无配置重仓龙头股</div>`;

    renderKlineChart(d);
    if (d.capital_flow) renderCapitalFlow(d.capital_flow);
  }

  function renderCapitalFlow(cf) {
    if (!cf) return;
    const ea = cf.engine_a || {};
    const eb = cf.engine_b || {};
    const diag = cf.diagnosis || {};

    const badge = $("flowDiagBadge");
    badge.textContent = diag.tag || "监测中";
    badge.className = "diag-badge " + (diag.tone || "neutral");
    $("flowDiagSummary").textContent = diag.summary || "--";

    const distBar = $("flowDistortionBar");
    if (diag.distortion_note) {
      distBar.classList.remove("hidden");
      distBar.textContent = diag.distortion_note;
    } else {
      distBar.classList.add("hidden");
    }

    // 4 KPI cells
    $("fkPrem").textContent = ea.premium_pct !== null && ea.premium_pct !== undefined ? fmtPct(ea.premium_pct) : "--";
    $("fkPrem").className = "num " + clsChg(ea.premium_pct);
    $("fkPremSub").textContent = ea.iopv ? `IOPV ${fmtNum(ea.iopv, 4)} · 市价 ${fmtNum(ea.price, 3)}` : "暂未披露IOPV";

    $("fkActive").textContent = `${fmtNum(ea.active_buy_ratio_pct, 1)}% / 委比 ${fmtPct(ea.orderbook_imbalance_pct, 1)}`;
    $("fkActive").className = "num " + (ea.active_buy_ratio_pct > 51 ? "up" : ea.active_buy_ratio_pct < 49 ? "down" : "");
    $("fkActiveSub").textContent = `外盘 ${fmtNum(ea.outer_vol_wan_shares, 1)}万股 · 内盘 ${fmtNum(ea.inner_vol_wan_shares, 1)}万股 · 差 ${fmtSigned(ea.active_net_wan, 0, "万")}`;

    $("fkLeadMain").textContent = eb.constituent_count > 0 ? fmtSigned(eb.main_net_wan, 1, "万") : "未配置成分股";
    $("fkLeadMain").className = "num " + clsChg(eb.main_net_wan);
    $("fkLeadSub").textContent =
      eb.constituent_count > 0
        ? `特大单 ${fmtSigned(eb.r0_net_wan, 0, "万")} · 大单 ${fmtSigned(eb.r1_net_wan, 0, "万")} · ${eb.inflow_count}/${eb.constituent_count}股净流入`
        : "可在 config.py 添加该ETF成分股映射";

    $("fkEtfMain").textContent = fmtSigned(ea.etf_main_net_wan, 1, "万");
    $("fkEtfMain").className = "num " + clsChg(ea.etf_main_net_wan);
    $("fkEtfSub").textContent = `特大 ${fmtSigned(ea.etf_r0_net_wan, 0, "万")} · 大单 ${fmtSigned(ea.etf_r1_net_wan, 0, "万")} · 散户 ${fmtSigned(ea.etf_retail_net_wan, 0, "万")}`;

    $("flowInflowRatio").textContent = eb.constituent_count
      ? `主力净流入 ${eb.inflow_count} / 净流出 ${eb.outflow_count}`
      : "";

    // Top-10 constituent table
    const cBody = $("constituentFlowBody");
    const list = eb.constituents || [];
    cBody.innerHTML = list.length
      ? list
          .map(
            (s) => `
          <tr>
            <td><strong>${s.name}</strong> <span class="muted small">${s.code}</span></td>
            <td class="num ${clsChg(s.pct_chg)}">${fmtPct(s.pct_chg)}</td>
            <td class="num ${clsChg(s.main_net_wan)}">${fmtSigned(s.main_net_wan, 1)}</td>
            <td class="num ${clsChg(s.r0_net_wan)}">${fmtSigned(s.r0_net_wan, 1)}</td>
            <td class="num ${clsChg(s.main_ratio_pct)}">${fmtPct(s.main_ratio_pct, 1)}</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="5" class="muted">暂无成分股资金穿透明细</td></tr>`;

    // 5-Level Orderbook strip
    const bids = ea.bids || [];
    const asks = ea.asks || [];
    const obHtml = (rows, sideLabel, cls) =>
      `<div class="ob-col"><div class="small muted" style="margin-bottom:3px;">${sideLabel}</div>` +
      (rows.length
        ? rows
            .map(
              (r, idx) =>
                `<div class="ob-row num"><span class="${cls}">${sideLabel[0]}${idx + 1} ${fmtNum(r.price, 3)}</span><span>${Math.round(r.vol / 100).toLocaleString()}手</span></div>`
            )
            .join("")
        : `<div class="muted small">非交易时段/无挂单</div>`) +
      `</div>`;
    $("orderbookBox").innerHTML = obHtml(bids, "买五档", "up") + obHtml(asks, "卖五档", "down");

    // Live Dual-Engine Intraday Series Chart
    renderLiveFlowChart(cf.live_series || []);
  }

  function renderLiveFlowChart(series) {
    const chart = ensureChart("liveFlow", "liveFlowChart");
    if (!chart) return;
    const times = series.map((p) => p.time);
    const leadMain = series.map((p) => p.leaders_main_net_wan);
    const prem = series.map((p) => (p.premium_pct !== null && p.premium_pct !== undefined ? p.premium_pct : null));

    chart.setOption(
      {
        animation: false,
        tooltip: { trigger: "axis", backgroundColor: "rgba(28,27,24,0.92)", textStyle: { color: "#fff", fontSize: 12 } },
        legend: { top: 0, textStyle: { fontSize: 11, color: "#6c675e" } },
        grid: { left: 56, right: 48, top: 28, bottom: 24 },
        xAxis: { type: "category", data: times, axisLabel: { fontSize: 10, color: "#6c675e" } },
        yAxis: [
          { type: "value", name: "主力(万)", nameTextStyle: { fontSize: 10 }, splitLine: { lineStyle: { color: "#eee8dc" } }, axisLabel: { fontSize: 10 } },
          { type: "value", name: "折溢价%", nameTextStyle: { fontSize: 10 }, splitLine: { show: false }, axisLabel: { fontSize: 10, formatter: "{value}%" } },
        ],
        series: [
          {
            name: "重仓主力净流(万)",
            type: "line",
            data: leadMain,
            smooth: true,
            symbolSize: 4,
            lineStyle: { width: 2, color: "#c43131" },
            itemStyle: { color: "#c43131" },
            areaStyle: { color: "rgba(196,49,49,0.08)" },
          },
          {
            name: "实时折溢价%",
            type: "line",
            yAxisIndex: 1,
            data: prem,
            smooth: true,
            symbolSize: 4,
            lineStyle: { width: 1.8, type: "dashed", color: "#1f4e79" },
            itemStyle: { color: "#1f4e79" },
          },
        ],
      },
      true
    );
  }

  async function loadMultiDayFlow(forceRefresh = false) {
    const code = state.activeCode || "159558";
    $("multiDaySummary").textContent = "正在拉取近10日真实重仓主力资金流…";
    const d = await apiJson(`/api/flow-history/${code}?days=10&refresh=${forceRefresh ? "true" : "false"}`);
    $("multiDaySummary").textContent = `近${d.days}日重仓主力累计 ${fmtSigned(d.cum_leaders_main_net_wan, 0, "万")} ｜ ETF自身累计 ${fmtSigned(d.cum_etf_main_net_wan, 0, "万")} ｜ 出现「越跌越买」${d.dip_buy_days}日`;
    const body = $("multiDayBody");
    body.innerHTML = (d.rows || [])
      .slice()
      .reverse()
      .map((r) => {
        const badgeCls =
          r.pattern === "越跌越买" || r.pattern === "量价齐升"
            ? "flag-badge"
            : r.pattern.includes("砸盘")
            ? "flag-badge good"
            : "flag-badge warn";
        return `
          <tr>
            <td class="num"><strong>${r.date}</strong></td>
            <td class="num">${fmtNum(r.close, 3)}</td>
            <td class="num ${clsChg(r.pct_chg)}">${fmtPct(r.pct_chg)}</td>
            <td class="num">${fmtNum(r.amount_yi, 2)}</td>
            <td class="num ${clsChg(r.leaders_main_net_wan)}">${fmtSigned(r.leaders_main_net_wan, 1)}</td>
            <td class="num ${clsChg(r.leaders_r0_net_wan)}">${fmtSigned(r.leaders_r0_net_wan, 1)}</td>
            <td class="num ${clsChg(r.etf_main_net_wan)}">${fmtSigned(r.etf_main_net_wan, 1)}</td>
            <td class="num ${clsChg(r.share_chg_yi)}">${r.share_chg_yi !== null && r.share_chg_yi !== undefined ? fmtSigned(r.share_chg_yi, 2) : "--"}</td>
            <td><span class="${badgeCls}">${r.pattern}</span></td>
          </tr>`;
      })
      .join("");
  }

  function renderKlineChart(d) {
    const chart = ensureChart("kline", "klineChart");
    if (!chart) return;
    const c = d.chart || {};
    const times = c.times || [];
    const shortTimes = times.map((t) => (d.timeframe === "daily" ? t : t.slice(5, 16)));
    const idxMap = new Map(times.map((t, i) => [t, i]));

    const markPoints = (c.markers || [])
      .map((m) => {
        const idx = idxMap.get(m.time);
        if (idx === undefined) return null;
        const isSell = m.type === "sell";
        const isInfo = m.type === "info";
        const color = isSell ? "#127c56" : isInfo ? "#8b6914" : "#c43131";
        return {
          name: m.label,
          coord: [idx, m.price],
          value: m.label,
          itemStyle: { color },
          symbol: isInfo ? "circle" : "pin",
          symbolSize: isInfo ? 14 : 38,
          symbolRotate: isSell ? 0 : 180,
          label: {
            show: true,
            position: isSell ? "top" : "bottom",
            formatter: m.label,
            fontSize: 10,
            color,
            backgroundColor: "rgba(255,255,255,0.92)",
            borderColor: color,
            borderWidth: 1,
            borderRadius: 3,
            padding: [2, 4],
          },
          tooltip: {
            formatter: () => `<strong>${m.label}</strong><br/>时间：${m.time}<br/>价格：${m.price}<br/>依据：${m.reason}`,
          },
        };
      })
      .filter(Boolean);

    const volData = (c.volumes || []).map((v) => ({
      value: v.value,
      itemStyle: { color: v.up ? "rgba(196,49,49,0.55)" : "rgba(18,124,86,0.55)" },
    }));

    const macdBarData = (c.macd || []).map((v) => ({
      value: v,
      itemStyle: { color: v >= 0 ? "#c43131" : "#127c56" },
    }));

    const isIntraday = d.timeframe !== "daily";
    chart.setOption(
      {
        animation: false,
        tooltip: { trigger: "axis", axisPointer: { type: "cross" }, backgroundColor: "rgba(28,27,24,0.92)", textStyle: { color: "#fff", fontSize: 12 } },
        axisPointer: { link: [{ xAxisIndex: "all" }] },
        grid: [
          { left: 58, right: 20, top: 18, height: "50%" },
          { left: 58, right: 20, top: "71%", height: "10%" },
          { left: 58, right: 20, top: "83%", height: "14%" },
        ],
        xAxis: [
          { type: "category", data: shortTimes, boundaryGap: true, axisLine: { lineStyle: { color: "#cfc8b9" } }, axisLabel: { show: false } },
          { type: "category", gridIndex: 1, data: shortTimes, boundaryGap: true, axisLine: { lineStyle: { color: "#cfc8b9" } }, axisLabel: { show: false } },
          { type: "category", gridIndex: 2, data: shortTimes, boundaryGap: true, axisLine: { lineStyle: { color: "#cfc8b9" } }, axisLabel: { fontSize: 11, color: "#6c675e" } },
        ],
        yAxis: [
          { scale: true, splitLine: { lineStyle: { color: "#eee8dc" } }, axisLabel: { fontSize: 11, color: "#6c675e" } },
          { scale: true, gridIndex: 1, splitNumber: 2, axisLabel: { show: false }, splitLine: { show: false } },
          { scale: true, gridIndex: 2, splitNumber: 3, axisLabel: { fontSize: 10, color: "#6c675e" }, splitLine: { lineStyle: { color: "#f0ebe0" } } },
        ],
        dataZoom: [
          { type: "inside", xAxisIndex: [0, 1, 2], start: Math.max(0, 100 - Math.min(100, Math.round((90 / Math.max(times.length, 1)) * 100))), end: 100 },
        ],
        series: [
          {
            name: "K线",
            type: "candlestick",
            data: c.candles || [],
            itemStyle: { color: "#c43131", color0: "#127c56", borderColor: "#c43131", borderColor0: "#127c56" },
            markPoint: { data: markPoints },
          },
          { name: isIntraday ? "VWAP" : "MA5", type: "line", data: isIntraday ? c.vwap : c.ma5, showSymbol: false, lineStyle: { width: 1.8, color: "#c58a17" } },
          { name: "BOLL上轨", type: "line", data: c.boll_up, showSymbol: false, lineStyle: { width: 1, type: "dashed", color: "#6b88a8" } },
          { name: "BOLL下轨", type: "line", data: c.boll_dn, showSymbol: false, lineStyle: { width: 1, type: "dashed", color: "#6b88a8" } },
          { name: "成交额(万)", type: "bar", xAxisIndex: 1, yAxisIndex: 1, data: volData },
          { name: "MACD柱", type: "bar", xAxisIndex: 2, yAxisIndex: 2, data: macdBarData },
          { name: "DIF", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: c.dif, showSymbol: false, lineStyle: { width: 1.4, color: "#1c1b18" } },
          { name: "DEA", type: "line", xAxisIndex: 2, yAxisIndex: 2, data: c.dea, showSymbol: false, lineStyle: { width: 1.4, color: "#d97706" } },
        ],
      },
      true
    );
  }

  /* ==================== PURE CLIENT-SIDE T CALCULATOR ==================== */
  function recalcTTrade() {
    const sellP = Number($("calcSellPrice").value) || 0;
    const buyP = Number($("calcBuyPrice").value) || 0;
    const shares = Math.max(0, Math.floor((Number($("calcShares").value) || 0) / 100) * 100);
    const baseShares = Math.max(100, Number($("calcBaseShares").value) || shares || 100);
    const rate = state.portfolio?.account?.commission_rate ?? 0.00005;

    const gross = (sellP - buyP) * shares;
    const fee = (sellP * shares + buyP * shares) * rate;
    const net = gross - fee;
    const spreadPct = buyP > 0 ? ((sellP - buyP) / buyP) * 100 : 0;
    const costDrop = baseShares > 0 ? net / baseShares : 0;
    const turnover = sellP * shares;

    $("calcResult").innerHTML = `
      <div><span>单边资金占用：</span><strong class="num">¥${turnover.toLocaleString("zh-CN", { maximumFractionDigits: 0 })}</strong> (${shares.toLocaleString()}股)</div>
      <div><span>价差幅度：</span><strong class="num ${clsChg(spreadPct)}">${fmtPct(spreadPct)}</strong> ｜ 双边佣金(万0.5免5)：<strong class="num">¥${fee.toFixed(2)}</strong></div>
      <div><span>单笔净收益：</span><strong class="num ${clsChg(net)}">${net >= 0 ? "+" : ""}¥${net.toFixed(2)}</strong></div>
      <div><span>摊低全部底仓成本：</span><strong class="num ${clsChg(costDrop)}">${costDrop >= 0 ? "-" : "+"}${Math.abs(costDrop).toFixed(4)} 元/股</strong></div>
    `;
  }

  /* ==================== NATIONAL TEAM (HUIJIN TOTAL POSITION WEIGHT) VIEW ==================== */
  async function loadNationalTeam(forceRefresh = false) {
    const d = await apiJson(`/api/national-team?refresh=${forceRefresh ? "true" : "false"}`);
    state.nationalTeam = d;
    renderNationalTeam(d);
  }

  function renderNationalTeam(d) {
    const rad = d.radar || {};
    const ps = d.position_structure || {};
    const cffex = d.cffex_citic?.latest || {};
    const cffexChg = cffex.net_short_chg;

    $("ntAsOf").textContent = `更新时间：${d.as_of || "--"}`;
    $("ntPositionMethod").textContent = `2025年末基准市值 ${Number(ps.base_total_mv_yi || 0).toLocaleString()}亿 → 当前估算 ${Number(ps.est_current_mv_yi || 0).toLocaleString()}亿`;

    $("ntKpiStrip").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">汇金总仓位水位 (2025年末=100%)</div>
        <div class="kpi-val num ${clsChg(ps.level_delta_20d_pct)}">${fmtNum(ps.total_position_level_pct, 1)}%</div>
        <div class="kpi-sub">较2025年末 ${fmtSigned(ps.level_delta_vs_base_pct, 1, "pct")} · 近20日 ${fmtSigned(ps.level_delta_20d_pct, 1, "pct")}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">估算当前核心宽基总市值</div>
        <div class="kpi-val num">${Number(ps.est_current_mv_yi || 0).toLocaleString()}亿</div>
        <div class="kpi-sub">${ps.below_base_count ?? 0}只宽基总份额已低于年报持仓(必然减持)</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">五维异动雷达分</div>
        <div class="kpi-val num ${rad.score >= 50 ? "up" : ""}">${rad.score ?? "--"} / 100</div>
        <div class="kpi-sub">${rad.level || "--"} · ${rad.direction || "--"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">已确认官方份额流 (${rad.latest_share_date || "--"})</div>
        <div class="kpi-val num ${clsChg(rad.confirmed_flow_1d_yi)}">${fmtSigned(rad.confirmed_flow_1d_yi, 1, "亿")}</div>
        <div class="kpi-sub">近5日 ${fmtSigned(rad.confirmed_flow_5d_yi, 1, "亿")} · 近20日 ${fmtSigned(rad.confirmed_flow_20d_yi, 1, "亿")}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">中信期货净空头 (${cffex.date || "--"})</div>
        <div class="kpi-val num">${cffex.total_net_short ? Number(cffex.total_net_short).toLocaleString() : "--"}手</div>
        <div class="kpi-sub ${cffexChg < 0 ? "up" : cffexChg > 0 ? "down" : ""}">日变动 ${cffexChg !== null && cffexChg !== undefined ? fmtSigned(cffexChg, 0, "手") : "--"} (减空偏多)</div>
      </div>
    `;

    // Render Huijin Charts
    renderNtWeightBarChart(ps.group_allocation || []);
    renderNtHistoryChart(ps.history_20d || []);

    // Group Allocation Table
    $("ntGroupAllocTable").innerHTML = (ps.group_allocation || [])
      .map(
        (g) => `
        <tr>
          <td><strong>${g.group}</strong> <span class="muted small">(${g.etf_count}只)</span></td>
          <td class="num muted">${Number(g.base_mv_yi).toLocaleString()}</td>
          <td class="num"><strong>${Number(g.current_mv_yi).toLocaleString()}</strong></td>
          <td class="num muted">${fmtNum(g.base_weight_pct, 2)}%</td>
          <td class="num muted">${fmtNum(g.weight_20d_ago_pct, 2)}%</td>
          <td class="num"><strong>${fmtNum(g.current_weight_pct, 2)}%</strong></td>
          <td class="num ${clsChg(g.weight_delta_vs_base_pct)}">${fmtSigned(g.weight_delta_vs_base_pct, 2, "pct")}</td>
          <td class="num ${clsChg(g.weight_delta_20d_pct)}">${fmtSigned(g.weight_delta_20d_pct, 2, "pct")}</td>
          <td class="num ${g.position_level_pct >= 100 ? "up" : "down"}">${fmtNum(g.position_level_pct, 1)}%</td>
        </tr>`
      )
      .join("");

    $("ntHighlights").innerHTML = (d.highlights || []).map((h) => `<li>${h}</li>`).join("");

    const spec = d.algorithm_spec || {};
    const w = spec.weights || {};
    const sub = rad.sub_scores || {};
    $("ntAlgoSpec").innerHTML = `
      <div><strong>D1 成交放量倍数 (${w.volume_ratio}分)</strong>：本次 <strong class="num">${sub.volume_ratio ?? 0}</strong> 分</div>
      <div><strong>D2 尾盘30m/末5m突袭 (${w.tail_surge}分)</strong>：本次 <strong class="num">${sub.tail_surge ?? 0}</strong> 分</div>
      <div><strong>D3 同指数对照差值 (${w.control_divergence}分)</strong>：本次 <strong class="num">${sub.control_divergence ?? 0}</strong> 分 (588080 vs 588000)</div>
      <div><strong>D4 官方份额净申赎 (${w.share_flow}分)</strong>：本次 <strong class="num">${sub.share_flow ?? 0}</strong> 分</div>
      <div><strong>D5 中信期货净空头 (${w.futures_confirm}分)</strong>：本次 <strong class="num">${sub.futures_confirm ?? 0}</strong> 分</div>
      <div class="muted small" style="margin-top:4px;">${ps.methodology || ""}</div>
    `;

    // 16 ETF detail table with portfolio share shift
    $("ntEtfTable").innerHTML = (d.etfs || [])
      .map((r) => {
        const flags = (r.flags || []).map((f) => `<span class="flag-badge">${f}</span>`).join("");
        const trimBadge = r.below_huijin_base
          ? `<span class="flag-badge warn">至少减${fmtNum(r.min_reduction_yi, 1)}亿份</span>`
          : "";
        return `
          <tr class="${r.is_control ? "ctrl-row" : ""}">
            <td><strong>${r.code}</strong> ${r.name}</td>
            <td>${r.group}</td>
            <td class="num muted">${r.is_control ? "对照组" : fmtNum(r.base_huijin_shares_yi, 1)}</td>
            <td class="num">${r.total_shares_yi !== null && r.total_shares_yi !== undefined ? fmtNum(r.total_shares_yi, 1) : "--"}</td>
            <td class="num">${r.is_control ? "--" : `${fmtNum(r.base_weight_pct, 1)}% → <strong>${fmtNum(r.current_weight_pct, 1)}%</strong>`}</td>
            <td class="num ${clsChg(r.weight_delta_pct)}">${r.is_control ? "--" : fmtSigned(r.weight_delta_pct, 2, "pct")}</td>
            <td class="num ${clsChg(r.pct_chg)}">${fmtPct(r.pct_chg)}</td>
            <td class="num">${fmtNum(r.amount_yi, 1)} <span class="muted">(${fmtNum(r.vol_ratio, 2)}×)</span></td>
            <td class="num ${r.tail_is_abnormal ? "up" : ""}">${fmtNum(r.tail30_pct, 1)}% <span class="muted">(${fmtNum(r.tail30_norm_pct, 1)}%)</span></td>
            <td class="num"><span class="${clsChg(r.flow_1d_yi)}">${r.flow_1d_yi !== null && r.flow_1d_yi !== undefined ? fmtSigned(r.flow_1d_yi, 1) : "--"}</span> / <span class="${clsChg(r.flow_5d_yi)}">${r.flow_5d_yi !== null && r.flow_5d_yi !== undefined ? fmtSigned(r.flow_5d_yi, 1) : "--"}</span></td>
            <td>${trimBadge}${flags || (!trimBadge ? '<span class="muted">--</span>' : "")}</td>
          </tr>`;
      })
      .join("");

    // CFFEX table
    $("ntCffexTable").innerHTML = (d.cffex_citic?.history || [])
      .slice()
      .reverse()
      .map((row) => {
        const chg = row.net_short_chg;
        const chgCls = chg === null || chg === undefined ? "" : chg < 0 ? "up" : chg > 0 ? "down" : "";
        return `
          <tr>
            <td class="num"><strong>${row.date}</strong></td>
            <td class="num">${Number(row.IH?.net_short ?? 0).toLocaleString()}</td>
            <td class="num">${Number(row.IF?.net_short ?? 0).toLocaleString()}</td>
            <td class="num">${Number(row.IC?.net_short ?? 0).toLocaleString()}</td>
            <td class="num">${Number(row.IM?.net_short ?? 0).toLocaleString()}</td>
            <td class="num"><strong>${Number(row.total_net_short ?? 0).toLocaleString()}</strong></td>
            <td class="num ${chgCls}">${chg !== null && chg !== undefined ? fmtSigned(chg, 0) : "--"}</td>
          </tr>`;
      })
      .join("");
  }

  function renderNtWeightBarChart(groups) {
    const chart = ensureChart("ntWeight", "ntWeightBarChart");
    if (!chart || !groups.length) return;
    const labels = groups.map((g) => g.group);
    const baseW = groups.map((g) => g.base_weight_pct);
    const curW = groups.map((g) => ({
      value: g.current_weight_pct,
      itemStyle: { color: g.weight_delta_vs_base_pct >= 0 ? "#c43131" : "#1f4e79" },
      label: {
        show: true,
        position: "top",
        fontSize: 10,
        color: g.weight_delta_vs_base_pct >= 0 ? "#c43131" : "#127c56",
        formatter: () => `${g.weight_delta_vs_base_pct >= 0 ? "+" : ""}${g.weight_delta_vs_base_pct.toFixed(1)}`,
      },
    }));

    chart.setOption(
      {
        animation: false,
        tooltip: {
          trigger: "axis",
          axisPointer: { type: "shadow" },
          backgroundColor: "rgba(28,27,24,0.92)",
          textStyle: { color: "#fff", fontSize: 12 },
        },
        legend: { top: 0, textStyle: { fontSize: 11, color: "#6c675e" } },
        grid: { left: 46, right: 16, top: 34, bottom: 28 },
        xAxis: { type: "category", data: labels, axisLabel: { fontSize: 11, color: "#1c1b18" } },
        yAxis: { type: "value", name: "占总仓位%", nameTextStyle: { fontSize: 10 }, splitLine: { lineStyle: { color: "#eee8dc" } }, axisLabel: { formatter: "{value}%" } },
        series: [
          { name: "2025年报占总仓%", type: "bar", data: baseW, barGap: "12%", itemStyle: { color: "#cfc8b9" } },
          { name: "当前估算占总仓%", type: "bar", data: curW },
        ],
      },
      true
    );
  }

  function renderNtHistoryChart(hist) {
    const chart = ensureChart("ntHist", "ntHistoryChart");
    if (!chart || !hist.length) return;
    const dates = hist.map((h) => h.date.slice(5));

    if (state.ntHistMode === "level") {
      const levels = hist.map((h) => h.position_level_pct);
      const flows = hist.map((h) => ({
        value: h.est_huijin_flow_yi,
        itemStyle: { color: h.est_huijin_flow_yi >= 0 ? "rgba(196,49,49,0.55)" : "rgba(18,124,86,0.55)" },
      }));
      chart.setOption(
        {
          animation: false,
          tooltip: { trigger: "axis", backgroundColor: "rgba(28,27,24,0.92)", textStyle: { color: "#fff", fontSize: 12 } },
          legend: { top: 0, textStyle: { fontSize: 11, color: "#6c675e" } },
          grid: { left: 50, right: 48, top: 34, bottom: 28 },
          xAxis: { type: "category", data: dates, axisLabel: { fontSize: 10 } },
          yAxis: [
            { type: "value", scale: true, name: "总仓位水位%", nameTextStyle: { fontSize: 10 }, splitLine: { lineStyle: { color: "#eee8dc" } }, axisLabel: { formatter: "{value}%" } },
            { type: "value", name: "日净流(亿)", nameTextStyle: { fontSize: 10 }, splitLine: { show: false } },
          ],
          series: [
            { name: "汇金总仓位水位%(2025年末=100%)", type: "line", data: levels, smooth: true, lineStyle: { width: 2.2, color: "#1c1b18" }, itemStyle: { color: "#1c1b18" } },
            { name: "当日估算净申赎(亿)", type: "bar", yAxisIndex: 1, data: flows },
          ],
        },
        true
      );
    } else {
      const grpColors = {
        "沪深300": "#1f4e79",
        "上证50": "#4d7aa8",
        "中证500": "#c58a17",
        "中证1000": "#d97706",
        "创业板": "#127c56",
        "科创50": "#c43131",
        "上证180": "#8b8579",
      };
      const grps = Object.keys(grpColors);
      chart.setOption(
        {
          animation: false,
          tooltip: { trigger: "axis", backgroundColor: "rgba(28,27,24,0.92)", textStyle: { color: "#fff", fontSize: 12 } },
          legend: { top: 0, textStyle: { fontSize: 10, color: "#6c675e" } },
          grid: { left: 46, right: 16, top: 34, bottom: 28 },
          xAxis: { type: "category", data: dates, boundaryGap: false, axisLabel: { fontSize: 10 } },
          yAxis: { type: "value", min: 0, max: 100, axisLabel: { formatter: "{value}%" } },
          series: grps.map((g) => ({
            name: g,
            type: "line",
            stack: "total",
            areaStyle: { opacity: 0.78 },
            showSymbol: false,
            lineStyle: { width: 1 },
            itemStyle: { color: grpColors[g] },
            data: hist.map((h) => h.group_weights?.[g] ?? 0),
          })),
        },
        true
      );
    }
  }

  /* ==================== MARKET SCAN VIEW ==================== */
  async function loadMarketScan(forceRefresh = false) {
    const d = await apiJson(`/api/market-scan?refresh=${forceRefresh ? "true" : "false"}`);
    state.marketScan = d.sectors || [];
    renderMarketScan();
  }

  function renderMarketScan() {
    const rows = (state.marketScan || []).slice().sort((a, b) => (b[state.marketSort] || 0) - (a[state.marketSort] || 0));
    $("marketScanTable").innerHTML = rows
      .map(
        (r) => `
        <tr>
          <td><strong>${r.code}</strong> ${r.name}</td>
          <td>${r.sector}</td>
          <td class="num">${fmtNum(r.price, 3)}</td>
          <td class="num ${clsChg(r.pct_1d)}">${fmtPct(r.pct_1d)}</td>
          <td class="num ${clsChg(r.pct_5d)}">${fmtPct(r.pct_5d)}</td>
          <td class="num ${clsChg(r.pct_20d)}">${fmtPct(r.pct_20d)}</td>
          <td class="num">${fmtNum(r.amount_yi, 2)}</td>
          <td class="num">${fmtNum(r.vol_ratio_20d, 2)}×</td>
          <td class="num">${r.ma_stack === "1111" ? '<span class="up">1111全多头</span>' : r.ma_stack}</td>
          <td class="num ${clsChg(r.macd)}">${fmtNum(r.macd, 4)}</td>
          <td>
            <button class="btn btn-ghost btn-xs open-kline-btn" data-code="${r.code}">看MACD+资金</button>
            <button class="btn btn-ghost btn-xs add-watch-btn" data-code="${r.code}" data-name="${r.name}">+自选</button>
          </td>
        </tr>`
      )
      .join("");

    $("marketScanTable").querySelectorAll(".open-kline-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeCode = btn.dataset.code;
        switchTab("macd");
        renderPortfolioActive();
        loadWorkbench(false);
        if (state.multiDayOpen) loadMultiDayFlow(false);
      });
    });
    $("marketScanTable").querySelectorAll(".add-watch-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiJson("/api/portfolio/item", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: btn.dataset.code, name: btn.dataset.name, held_shares: 0, note: "全市场扫描加入观察" }),
        });
        await loadPortfolio();
        btn.textContent = "已加入";
        btn.disabled = true;
      });
    });
  }

  /* ==================== EVENTS & INIT ==================== */
  function bindEvents() {
    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.addEventListener("click", () => switchTab(b.dataset.tab));
    });

    document.querySelectorAll("#refreshFreqBtns .freq-btn").forEach((b) => {
      b.addEventListener("click", () => setRefreshFreq(Number(b.dataset.ms)));
    });

    $("refreshBtn").addEventListener("click", async () => {
      await loadPortfolio();
      if (state.activeTab === "macd") {
        await loadWorkbench(true);
        if (state.multiDayOpen) await loadMultiDayFlow(true);
      }
      if (state.activeTab === "huijin") await loadNationalTeam(true);
      if (state.activeTab === "market") await loadMarketScan(true);
    });

    $("tfButtons").querySelectorAll(".tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.timeframe = btn.dataset.tf;
        $("tfButtons").querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
        loadWorkbench(false);
      });
    });

    $("toggleMultiDayBtn").addEventListener("click", async () => {
      state.multiDayOpen = !state.multiDayOpen;
      $("multiDayPanel").classList.toggle("hidden", !state.multiDayOpen);
      $("toggleMultiDayBtn").textContent = state.multiDayOpen ? "收起近10日资金复盘" : "展开近10日资金复盘";
      if (state.multiDayOpen) await loadMultiDayFlow(false);
    });

    $("ntHistModeBtns").querySelectorAll(".tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.ntHistMode = btn.dataset.mode;
        $("ntHistModeBtns").querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (state.nationalTeam?.position_structure?.history_20d) {
          renderNtHistoryChart(state.nationalTeam.position_structure.history_20d);
        }
      });
    });

    $("marketSortBtns").querySelectorAll(".tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.marketSort = btn.dataset.sort;
        $("marketSortBtns").querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
        renderMarketScan();
      });
    });

    $("toggleAddFormBtn").addEventListener("click", () => openEditForm(null));
    $("cancelAddBtn").addEventListener("click", () => $("portfolioForm").classList.add("hidden"));

    $("portfolioForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        code: $("pfCode").value.trim(),
        name: $("pfName").value.trim() || null,
        held_shares: Number($("pfHeld").value) || 0,
        sellable_shares: Number($("pfSellable").value) || 0,
        avg_cost: Number($("pfCost").value) || 0,
        note: $("pfNote").value.trim(),
      };
      await apiJson("/api/portfolio/item", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      $("portfolioForm").classList.add("hidden");
      state.activeCode = payload.code;
      await loadPortfolio();
      await loadWorkbench(true);
    });

    $("saveCashBtn").addEventListener("click", async () => {
      const cash = Number($("cashInput").value) || 0;
      await apiJson("/api/portfolio/account", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ available_cash: cash }),
      });
      await loadPortfolio();
      await loadWorkbench(true);
    });

    ["calcSellPrice", "calcBuyPrice", "calcShares", "calcBaseShares"].forEach((id) => {
      $(id).addEventListener("input", recalcTTrade);
    });

    document.querySelectorAll(".calc-presets button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ratio = Number(btn.dataset.ratio);
        const base = Number($("calcBaseShares").value) || 200000;
        $("calcShares").value = Math.max(100, Math.floor((base * ratio) / 100) * 100);
        recalcTTrade();
      });
    });
  }

  async function init() {
    bindEvents();
    await loadPortfolio();
    await loadWorkbench(false);
    recalcTTrade();
    setRefreshFreq(5000); // Default to 5s live refresh; user can switch to 2s / 15s / pause anytime
  }

  init().catch((err) => console.error("Init error:", err));
})();
