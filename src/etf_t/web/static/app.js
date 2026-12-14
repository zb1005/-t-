/* Streamlined A-share MACD Intraday T & National Team Radar Frontend */
(function () {
  "use strict";

  const state = {
    activeTab: "macd",
    activeCode: "159558",
    timeframe: "5m",
    portfolio: null,
    workbench: null,
    nationalTeam: null,
    marketScan: null,
    marketSort: "pct_20d",
    chart: null,
    autoTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function fmtPct(v) {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    const n = Number(v);
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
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
      if (state.chart) state.chart.resize();
    } else if (tab === "huijin" && !state.nationalTeam) {
      loadNationalTeam(false);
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
      const tagText = isHeld
        ? `持仓 ${Number(it.held_shares).toLocaleString()}股`
        : "空仓关注";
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

  /* ==================== MACD WORKBENCH ==================== */
  async function loadWorkbench(forceRefresh = false) {
    const code = state.activeCode || "159558";
    const data = await apiJson(
      `/api/workbench/${code}?timeframe=${state.timeframe}&refresh=${forceRefresh ? "true" : "false"}`
    );
    state.workbench = data;
    renderWorkbench(data);
  }

  function renderWorkbench(d) {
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

    $("qmIopv").textContent = q.iopv
      ? `${fmtNum(q.iopv, 3)} (${fmtPct(q.premium_pct)})`
      : "--";
    $("qmAmt").textContent = q.amount_rmb ? fmtNum(q.amount_rmb / 1e8, 2) + " 亿" : "--";

    if (pos) {
      const pnlStr = `${pos.pnl_rmb >= 0 ? "+" : ""}¥${Math.round(pos.pnl_rmb).toLocaleString()} (${fmtPct(pos.pnl_pct)})`;
      $("qmPos").textContent = `¥${Math.round(pos.market_value).toLocaleString()} · ${pnlStr}`;
      $("qmPos").className = "num " + clsChg(pos.pnl_rmb);
      $("calcBaseShares").value = pos.held_shares;
      if (pos.suggested_t_shares > 0) $("calcShares").value = pos.suggested_t_shares;
    } else {
      $("qmPos").textContent = "空仓观察";
      $("qmPos").className = "num muted";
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
    const labels = [
      ["daily", "日线"],
      ["15m", "15分钟"],
      ["5m", "5分钟"],
      ["1m", "1分钟"],
    ];
    labels.forEach(([k, label]) => {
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

    // Guards
    const tg = d.trend_guard || {};
    $("trendGuardBox").className = "guard-box" + (tg.active ? " warn" : "");
    $("trendGuardBox").innerHTML = `<strong>开盘30m趋势开关：</strong>${tg.label || "--"}<div class="muted">${tg.detail || ""}</div>`;

    const tm = d.time_guard || {};
    $("timeGuardBox").innerHTML = `<strong>做T时间窗：</strong>${tm.label || "--"}<div class="muted">${tm.advice || ""}</div>`;

    const iopvBox = $("iopvWarnBox");
    if (d.iopv_warning) {
      iopvBox.classList.remove("hidden");
      iopvBox.innerHTML = `<strong>IOPV折溢价提醒：</strong>${d.iopv_warning}`;
    } else {
      iopvBox.classList.add("hidden");
    }

    // Key levels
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
      .map(
        ([k, v]) =>
          `<div class="level-pill"><span class="muted">${k}</span><strong class="num">${
            typeof v === "number" ? fmtNum(v, 3) : v || "--"
          }</strong></div>`
      )
      .join("");

    // Leaders
    const leaders = d.leaders || [];
    $("leadersList").innerHTML = leaders.length
      ? leaders
          .map(
            (l) => `
          <div class="leader-item">
            <span>${l.name} <span class="muted small">${l.code}</span></span>
            <span class="num ${clsChg(l.pct_chg)}">${fmtPct(l.pct_chg)}</span>
          </div>`
          )
          .join("")
      : `<div class="muted small">暂无配置重仓龙头股</div>`;

    renderKlineChart(d);
  }

  function renderKlineChart(d) {
    const dom = $("klineChart");
    if (!state.chart) {
      state.chart = echarts.init(dom);
      window.addEventListener("resize", () => state.chart && state.chart.resize());
    }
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
          symbol: isSell ? "pin" : isInfo ? "circle" : "pin",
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
    const option = {
      animation: false,
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross" },
        backgroundColor: "rgba(28,27,24,0.92)",
        textStyle: { color: "#fff", fontSize: 12 },
      },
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
        { scale: true, splitArea: { show: false }, splitLine: { lineStyle: { color: "#eee8dc" } }, axisLabel: { fontSize: 11, color: "#6c675e" } },
        { scale: true, gridIndex: 1, splitNumber: 2, axisLabel: { show: false }, splitLine: { show: false } },
        { scale: true, gridIndex: 2, splitNumber: 3, axisLabel: { fontSize: 10, color: "#6c675e" }, splitLine: { lineStyle: { color: "#f0ebe0" } } },
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1, 2], start: Math.max(0, 100 - Math.min(100, Math.round(90 / Math.max(times.length, 1) * 100))), end: 100 },
      ],
      series: [
        {
          name: "K线",
          type: "candlestick",
          data: c.candles || [],
          itemStyle: {
            color: "#c43131",
            color0: "#127c56",
            borderColor: "#c43131",
            borderColor0: "#127c56",
          },
          markPoint: { data: markPoints },
        },
        {
          name: isIntraday ? "VWAP" : "MA5",
          type: "line",
          data: isIntraday ? c.vwap : c.ma5,
          smooth: false,
          showSymbol: false,
          lineStyle: { width: 1.8, color: "#c58a17" },
        },
        {
          name: "BOLL上轨",
          type: "line",
          data: c.boll_up,
          showSymbol: false,
          lineStyle: { width: 1, type: "dashed", color: "#6b88a8" },
        },
        {
          name: "BOLL下轨",
          type: "line",
          data: c.boll_dn,
          showSymbol: false,
          lineStyle: { width: 1, type: "dashed", color: "#6b88a8" },
        },
        {
          name: "成交额(万)",
          type: "bar",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: volData,
        },
        {
          name: "MACD柱",
          type: "bar",
          xAxisIndex: 2,
          yAxisIndex: 2,
          data: macdBarData,
        },
        {
          name: "DIF",
          type: "line",
          xAxisIndex: 2,
          yAxisIndex: 2,
          data: c.dif,
          showSymbol: false,
          lineStyle: { width: 1.4, color: "#1c1b18" },
        },
        {
          name: "DEA",
          type: "line",
          xAxisIndex: 2,
          yAxisIndex: 2,
          data: c.dea,
          showSymbol: false,
          lineStyle: { width: 1.4, color: "#d97706" },
        },
      ],
    };
    state.chart.setOption(option, true);
  }

  /* ==================== PURE CLIENT-SIDE T CALCULATOR ==================== */
  function recalcTTrade() {
    const sellP = Number($("calcSellPrice").value) || 0;
    const buyP = Number($("calcBuyPrice").value) || 0;
    const shares = Math.max(0, Math.floor((Number($("calcShares").value) || 0) / 100) * 100);
    const baseShares = Math.max(100, Number($("calcBaseShares").value) || shares || 100);
    const rate = state.portfolio?.account?.commission_rate ?? 0.00005;

    const gross = (sellP - buyP) * shares;
    const fee = (sellP * shares + buyP * shares) * rate; // 免5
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

  /* ==================== NATIONAL TEAM VIEW ==================== */
  async function loadNationalTeam(forceRefresh = false) {
    const d = await apiJson(`/api/national-team?refresh=${forceRefresh ? "true" : "false"}`);
    state.nationalTeam = d;
    renderNationalTeam(d);
  }

  function renderNationalTeam(d) {
    const rad = d.radar || {};
    const cffex = d.cffex_citic?.latest || {};
    const cffexChg = cffex.net_short_chg;

    $("ntAsOf").textContent = `更新时间：${d.as_of || "--"}`;

    $("ntKpiStrip").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">五维异动雷达分</div>
        <div class="kpi-val num ${rad.score >= 50 ? "up" : ""}">${rad.score ?? "--"} / 100</div>
        <div class="kpi-sub">${rad.level || "--"} · ${rad.direction || "--"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">15只汇金宽基成交 / 放量</div>
        <div class="kpi-val num">${fmtNum(rad.core_amount_yi, 1)}亿</div>
        <div class="kpi-sub">放量 ${fmtNum(rad.agg_vol_ratio, 2)}× (20日均 ${fmtNum(rad.core_avg20_yi, 1)}亿)</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">尾盘30m异常品种数</div>
        <div class="kpi-val num ${rad.tail_abnormal_count > 0 ? "up" : ""}">${rad.tail_abnormal_count ?? 0} 只</div>
        <div class="kpi-sub">588080 vs 588000 差值 ${d.control_pair?.tail30_spread_pct !== undefined ? (d.control_pair.tail30_spread_pct >= 0 ? "+" : "") + d.control_pair.tail30_spread_pct + "pct" : "--"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">已确认份额净申赎 (${rad.latest_share_date || "--"})</div>
        <div class="kpi-val num ${clsChg(rad.confirmed_flow_1d_yi)}">${rad.confirmed_flow_1d_yi >= 0 ? "+" : ""}${fmtNum(rad.confirmed_flow_1d_yi, 1)}亿</div>
        <div class="kpi-sub">近5日 ${rad.confirmed_flow_5d_yi >= 0 ? "+" : ""}${fmtNum(rad.confirmed_flow_5d_yi, 1)}亿 · 近20日 ${rad.confirmed_flow_20d_yi >= 0 ? "+" : ""}${fmtNum(rad.confirmed_flow_20d_yi, 1)}亿</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">中信期货净空头 (${cffex.date || "--"})</div>
        <div class="kpi-val num">${cffex.total_net_short ? Number(cffex.total_net_short).toLocaleString() : "--"}手</div>
        <div class="kpi-sub ${cffexChg < 0 ? "up" : cffexChg > 0 ? "down" : ""}">日变动 ${cffexChg !== null && cffexChg !== undefined ? (cffexChg > 0 ? "+" : "") + cffexChg.toLocaleString() + "手" : "--"} (减空偏多)</div>
      </div>
    `;

    $("ntHighlights").innerHTML = (d.highlights || []).map((h) => `<li>${h}</li>`).join("");

    const spec = d.algorithm_spec || {};
    const w = spec.weights || {};
    const sub = rad.sub_scores || {};
    $("ntAlgoSpec").innerHTML = `
      <div><strong>D1 成交放量倍数 (权重${w.volume_ratio}分)</strong>：本次 <strong class="num">${sub.volume_ratio ?? 0}</strong> 分 — 盘中按时间进度折算 vs 20日均额</div>
      <div><strong>D2 尾盘30m/末5m突袭 (权重${w.tail_surge}分)</strong>：本次 <strong class="num">${sub.tail_surge ?? 0}</strong> 分 — 相对自身15日中位数常态</div>
      <div><strong>D3 同指数对照差值 (权重${w.control_divergence}分)</strong>：本次 <strong class="num">${sub.control_divergence ?? 0}</strong> 分 — 汇金重仓588080 vs 非汇金对照588000</div>
      <div><strong>D4 官方份额净申赎 (权重${w.share_flow}分)</strong>：本次 <strong class="num">${sub.share_flow ?? 0}</strong> 分 — 上交所官方份额（严禁拿T-1当今日）</div>
      <div><strong>D5 期指交叉验证 (权重${w.futures_confirm}分)</strong>：本次 <strong class="num">${sub.futures_confirm ?? 0}</strong> 分 — 中金所中信期货IH/IF/IC/IM净空头变动</div>
    `;

    const tbody = $("ntEtfTable");
    tbody.innerHTML = (d.etfs || [])
      .map((r) => {
        const flags = (r.flags || []).map((f) => `<span class="flag-badge">${f}</span>`).join("");
        return `
          <tr class="${r.is_control ? "ctrl-row" : ""}">
            <td><strong>${r.code}</strong> ${r.name}</td>
            <td>${r.group}</td>
            <td class="num">${r.is_control ? "对照组" : r.huijin_ratio_pct.toFixed(1) + "%"}</td>
            <td class="num ${clsChg(r.pct_chg)}">${fmtPct(r.pct_chg)}</td>
            <td class="num">${fmtNum(r.amount_yi, 2)}</td>
            <td class="num muted">${fmtNum(r.avg20_yi, 2)}</td>
            <td class="num ${r.vol_ratio >= 1.5 ? "up" : ""}">${fmtNum(r.vol_ratio, 2)}×</td>
            <td class="num ${r.tail_is_abnormal ? "up" : ""}">${fmtNum(r.tail30_pct, 1)}% <span class="muted">(${fmtNum(r.tail30_norm_pct, 1)}%)</span></td>
            <td class="num ${r.tail5_pct >= 10 ? "up" : ""}">${fmtNum(r.tail5_pct, 1)}%</td>
            <td class="num ${clsChg(r.flow_1d_yi)}">${r.flow_1d_yi !== null && r.flow_1d_yi !== undefined ? (r.flow_1d_yi >= 0 ? "+" : "") + fmtNum(r.flow_1d_yi, 1) : "--"}</td>
            <td class="num ${clsChg(r.flow_5d_yi)}">${r.flow_5d_yi !== null && r.flow_5d_yi !== undefined ? (r.flow_5d_yi >= 0 ? "+" : "") + fmtNum(r.flow_5d_yi, 1) : "--"}</td>
            <td>${flags || '<span class="muted">--</span>'}</td>
          </tr>
        `;
      })
      .join("");

    const cBody = $("ntCffexTable");
    cBody.innerHTML = (d.cffex_citic?.history || [])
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
            <td class="num ${chgCls}">${chg !== null && chg !== undefined ? (chg > 0 ? "+" : "") + chg.toLocaleString() : "--"}</td>
          </tr>
        `;
      })
      .join("");
  }

  /* ==================== MARKET SCAN VIEW ==================== */
  async function loadMarketScan(forceRefresh = false) {
    const d = await apiJson(`/api/market-scan?refresh=${forceRefresh ? "true" : "false"}`);
    state.marketScan = d.sectors || [];
    renderMarketScan();
  }

  function renderMarketScan() {
    const rows = (state.marketScan || []).slice().sort((a, b) => (b[state.marketSort] || 0) - (a[state.marketSort] || 0));
    const tbody = $("marketScanTable");
    tbody.innerHTML = rows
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
            <button class="btn btn-ghost btn-xs open-kline-btn" data-code="${r.code}">看MACD图</button>
            <button class="btn btn-ghost btn-xs add-watch-btn" data-code="${r.code}" data-name="${r.name}">+自选</button>
          </td>
        </tr>
      `
      )
      .join("");

    tbody.querySelectorAll(".open-kline-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeCode = btn.dataset.code;
        switchTab("macd");
        renderPortfolioActive();
        loadWorkbench(false);
      });
    });
    tbody.querySelectorAll(".add-watch-btn").forEach((btn) => {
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

    $("refreshBtn").addEventListener("click", async () => {
      await loadPortfolio();
      if (state.activeTab === "macd") await loadWorkbench(true);
      if (state.activeTab === "huijin") await loadNationalTeam(true);
      if (state.activeTab === "market") await loadMarketScan(true);
    });

    $("autoRefreshToggle").addEventListener("change", (e) => {
      if (state.autoTimer) clearInterval(state.autoTimer);
      state.autoTimer = null;
      if (e.target.checked) {
        state.autoTimer = setInterval(() => {
          if (state.activeTab === "macd") loadWorkbench(true);
        }, 15000);
      }
    });

    $("tfButtons").querySelectorAll(".tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.timeframe = btn.dataset.tf;
        $("tfButtons").querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
        loadWorkbench(false);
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
  }

  init().catch((err) => console.error("Init error:", err));
})();
