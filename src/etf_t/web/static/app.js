/* Streamlined A-share MACD Intraday T, Audio Alerts, Dual-Engine Flow, 2Y Huijin & Daily Archive */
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
    ntHistSpan: "20d",       // "20d" | "1y" | "2y"
    multiDayOpen: false,
    audioEnabled: localStorage.getItem("etf_t_audio_enabled") !== "false",
    audioCtx: null,
    seenAlertKeys: new Set(),
    todayAlerts: [],
    workbenchLoadedKeys: new Set(),
    archiveDates: [],
    activeArchiveDate: null,
    archiveBundle: null,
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

  function escHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function todayIsoLocal() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function halfHourSlot(tsStr) {
    // Dedup bucket per 30 minutes so 2s/5s polling never spams the same signal
    const t = tsStr && tsStr.length >= 16 ? tsStr.slice(11, 16) : new Date().toTimeString().slice(0, 5);
    const hh = t.slice(0, 2);
    const mm = Number(t.slice(3, 5)) < 30 ? "00" : "30";
    return `${hh}:${mm}`;
  }

  async function apiJson(url, opts = {}, timeoutMs = 15000) {
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
    try {
      const res = await fetch(url, controller ? { ...opts, signal: controller.signal } : opts);
      if (!res.ok) {
        const txt = await res.text();
        throw new Error(`HTTP ${res.status}: ${txt.slice(0, 140)}`);
      }
      return await res.json();
    } catch (err) {
      if (err && err.name === "AbortError") {
        throw new Error(`请求超时(${Math.round(timeoutMs / 1000)}s)`);
      }
      throw err;
    } finally {
      if (timer) clearTimeout(timer);
    }
  }

  function ensureChart(key, domId) {
    if (typeof echarts === "undefined") return null;
    const dom = $(domId);
    if (!dom) return null;
    if (!state.charts[key]) {
      state.charts[key] = echarts.init(dom);
      window.addEventListener("resize", () => state.charts[key] && state.charts[key].resize());
    }
    return state.charts[key];
  }

  /* ==================== WEB AUDIO ALERT SYNTHESIZER & LIVE LOG ==================== */
  function unlockAudio() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return null;
      if (!state.audioCtx) {
        state.audioCtx = new AudioCtx();
      }
      if (state.audioCtx.state === "suspended") {
        state.audioCtx.resume().catch(() => {});
      }
      return state.audioCtx;
    } catch {
      return null;
    }
  }

  function playAlertSound(kind = "buy") {
    if (!state.audioEnabled && kind !== "test") return;
    const ctx = unlockAudio();
    if (!ctx) return;

    const patterns = {
      buy: { wave: "sine", notes: [523.25, 659.25, 880.0], gap: 0.13, dur: 0.22, gain: 0.18 },      // Ascending triad: 低吸 / 接回
      sell: { wave: "triangle", notes: [880.0, 698.46, 523.25], gap: 0.13, dur: 0.22, gain: 0.18 }, // Descending chime: 高抛 / 诱多
      warn: { wave: "sine", notes: [740.0, 740.0], gap: 0.18, dur: 0.18, gain: 0.16 },              // Double pulse: 折溢价/单边保护
      test: { wave: "sine", notes: [587.33, 880.0], gap: 0.14, dur: 0.20, gain: 0.16 },
      plan_buy: { wave: "triangle", notes: [523.25, 659.25, 783.99, 1046.5], gap: 0.12, dur: 0.24, gain: 0.22 },
      plan_sell: { wave: "triangle", notes: [1046.5, 783.99, 659.25, 523.25], gap: 0.12, dur: 0.24, gain: 0.22 },
      plan_stop: { wave: "sawtooth", notes: [880.0, 622.25, 880.0, 622.25], gap: 0.14, dur: 0.22, gain: 0.18 },
      bull_trap: { wave: "triangle", notes: [987.77, 880.0, 698.46, 523.25], gap: 0.10, dur: 0.22, gain: 0.23 },
    };
    const cfg = patterns[kind] || patterns.buy;
    const now = ctx.currentTime + 0.02;

    cfg.notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = cfg.wave;
      osc.frequency.setValueAtTime(freq, now + idx * cfg.gap);
      g.gain.setValueAtTime(0.0001, now + idx * cfg.gap);
      g.gain.exponentialRampToValueAtTime(cfg.gain, now + idx * cfg.gap + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, now + idx * cfg.gap + cfg.dur);
      osc.connect(g);
      g.connect(ctx.destination);
      osc.start(now + idx * cfg.gap);
      osc.stop(now + idx * cfg.gap + cfg.dur + 0.02);
    });
  }

  function syncAudioUi() {
    const btn = $("audioToggleBtn");
    if (!btn) return;
    btn.classList.toggle("active", state.audioEnabled);
    btn.textContent = state.audioEnabled ? "🔔 提醒音:开" : "🔕 提醒音:关";
  }

  function showToast(side, title, detail) {
    const box = $("toastContainer");
    if (!box) return;
    const card = document.createElement("div");
    card.className = `toast-card ${side || "info"}`;
    const icon = side === "sell" ? "🔔 高抛提示" : side === "buy" ? "🔔 低吸/接回" : side === "warn" ? "⚠️ 盘中警示" : "🔔 提醒";
    card.innerHTML = `
      <div class="toast-head">
        <span>${icon} · ${escHtml(title)}</span>
        <button class="toast-close" type="button" aria-label="关闭">&times;</button>
      </div>
      <div class="muted">${escHtml(detail)}</div>
    `;
    card.querySelector(".toast-close").addEventListener("click", () => card.remove());
    box.appendChild(card);
    while (box.children.length > 4) box.firstChild.remove();
    setTimeout(() => card.isConnected && card.remove(), 9500);
  }

  function sidePillHtml(side) {
    if (side === "sell") return '<span class="side-pill sell">高抛/卖点</span>';
    if (side === "buy") return '<span class="side-pill buy">低吸/接回</span>';
    if (side === "warn") return '<span class="side-pill warn">风控预警</span>';
    return '<span class="side-pill info">观察</span>';
  }

  function renderLiveAlertLog() {
    const body = $("liveAlertLogBody");
    const cnt = $("alertLogCount");
    if (!body) return;
    if (cnt) cnt.textContent = `今日 ${state.todayAlerts.length} 条`;
    if (!state.todayAlerts.length) {
      body.innerHTML = `<tr><td colspan="7" class="muted">今日暂无触发的做T声音提醒（盘中出现有效MACD拐点、主力逆势吸筹/诱多或折溢价≥0.35%时自动响铃并记录）</td></tr>`;
      return;
    }
    body.innerHTML = state.todayAlerts
      .slice()
      .reverse()
      .map(
        (a) => `
        <tr>
          <td class="num"><strong>${escHtml(a.time || "--")}</strong></td>
          <td><strong>${escHtml(a.code)}</strong> <span class="muted">${escHtml(a.name || "")}</span></td>
          <td>${sidePillHtml(a.side)}</td>
          <td><strong>${escHtml(a.title)}</strong></td>
          <td class="num">${a.price !== null && a.price !== undefined ? fmtNum(a.price, 3) : "--"}</td>
          <td class="small">${escHtml(a.flow_tag || "--")}</td>
          <td class="small muted">${escHtml(a.reason || "")}</td>
        </tr>`
      )
      .join("");
  }

  async function loadTodayAlerts(dateIso) {
    const day = dateIso || todayIsoLocal();
    try {
      const res = await apiJson(`/api/alerts/${day}`);
      state.todayAlerts = res.alerts || [];
      state.todayAlerts.forEach((a) => {
        if (a.signal_key) state.seenAlertKeys.add(a.signal_key);
      });
      renderLiveAlertLog();
    } catch (err) {
      console.warn("Load today alerts warning:", err);
    }
  }

  function fireIntradayAlert(alertObj) {
    if (!alertObj || !alertObj.signal_key) return;
    if (state.seenAlertKeys.has(alertObj.signal_key)) return;
    state.seenAlertKeys.add(alertObj.signal_key);

    playAlertSound(alertObj.sound_kind || alertObj.side);
    const pricePart = alertObj.price ? ` @ ${fmtNum(alertObj.price, 3)}` : "";
    showToast(alertObj.side, `${alertObj.code} ${alertObj.title}${pricePart}`, alertObj.reason || alertObj.flow_tag || "");

    const rec = {
      date: alertObj.date || todayIsoLocal(),
      time: alertObj.time || new Date().toTimeString().slice(0, 8),
      code: alertObj.code,
      name: alertObj.name || "",
      signal_key: alertObj.signal_key,
      side: alertObj.side || "info",
      title: alertObj.title,
      price: alertObj.price ?? null,
      reason: alertObj.reason || "",
      flow_tag: alertObj.flow_tag || "",
    };
    state.todayAlerts.push(rec);
    renderLiveAlertLog();

    apiJson("/api/alerts/log", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(rec),
    }).catch((err) => console.warn("Persist alert log warning:", err));
  }

  function evaluateLiveFlowAndIopvAlerts(wb) {
    if (!wb || !wb.code) return;
    const capMode = wb.capability?.mode || "watch_only";
    const canSell = capMode === "reverse_t_only" || capMode === "both_t";
    const q = wb.quote || {};
    const price = Number(q.price || 0) || null;
    const ts = String(q.update_time || "");
    const tradeDay = ts.length >= 10 && /^\d{4}-\d{2}-\d{2}/.test(ts) ? ts.slice(0, 10) : todayIsoLocal();
    const slot = halfHourSlot(ts);
    const cf = wb.capital_flow || {};
    const diag = cf.diagnosis || {};
    const flowTag = diag.tag || "";

    if (diag.tone === "warn_high" && canSell) {
      fireIntradayAlert({
        date: tradeDay,
        code: wb.code,
        name: wb.name,
        signal_key: `${wb.code}:flow:${tradeDay}:warn_high:${slot}`,
        side: "sell",
        title: "双引擎诱多预警 · 留意反T高抛",
        price,
        flow_tag: flowTag,
        reason: diag.summary || "ETF冲高但底层重仓主力净流出，防拉高出货",
      });
    } else if (diag.tone === "bull_dip") {
      fireIntradayAlert({
        date: tradeDay,
        code: wb.code,
        name: wb.name,
        signal_key: `${wb.code}:flow:${tradeDay}:bull_dip:${slot}`,
        side: "buy",
        title: "主力逆势暗中吸筹 · 留意低吸/接回",
        price,
        flow_tag: flowTag,
        reason: diag.summary || "ETF回落但底层重仓主力逆势净流入",
      });
    }

    const prem = q.premium_pct;
    if (prem !== null && prem !== undefined && !Number.isNaN(Number(prem))) {
      const pNum = Number(prem);
      if (pNum >= 0.35 && canSell) {
        fireIntradayAlert({
          date: tradeDay,
          code: wb.code,
          name: wb.name,
          signal_key: `${wb.code}:iopv:${tradeDay}:high:${slot}`,
          side: "warn",
          title: `IOPV高溢价(${fmtPct(pNum)}) · 反T高抛占优`,
          price,
          flow_tag: flowTag,
          reason: wb.iopv_warning || "场内显著高于实时净值，严禁追买，反T高抛占优",
        });
      } else if (pNum <= -0.35) {
        fireIntradayAlert({
          date: tradeDay,
          code: wb.code,
          name: wb.name,
          signal_key: `${wb.code}:iopv:${tradeDay}:low:${slot}`,
          side: "warn",
          title: `IOPV深折价(${fmtPct(pNum)}) · 低吸接回占优`,
          price,
          flow_tag: flowTag,
          reason: wb.iopv_warning || "场内显著低于实时净值，高抛谨慎，低吸接回占优",
        });
      }
    }
  }

  function evaluateWorkbenchAlerts(wb) {
    if (!wb || !wb.code) return;
    const capMode = wb.capability?.mode || "watch_only";
    const canSell = capMode === "reverse_t_only" || capMode === "both_t";
    const q = wb.quote || {};
    const ts = String(q.update_time || "");
    const tradeDay = ts.length >= 10 && /^\d{4}-\d{2}-\d{2}/.test(ts) ? ts.slice(0, 10) : todayIsoLocal();
    const flowTag = wb.capital_flow?.diagnosis?.tag || "";

    const loadKey = `${wb.code}:${wb.timeframe}`;
    const isInitial = !state.workbenchLoadedKeys.has(loadKey);
    state.workbenchLoadedKeys.add(loadKey);

    // 1. Evaluate intraday MACD markers (strictly zero orphan sell alerts for watch_only / t1_locked)
    if (wb.timeframe !== "daily") {
      const times = wb.chart?.times || [];
      const markers = wb.chart?.markers || [];
      const latestDay = times.length ? String(times[times.length - 1]).slice(0, 10) : tradeDay;
      const lastIdx = times.length - 1;
      const idxMap = new Map(times.map((t, i) => [t, i]));

      markers.forEach((m) => {
        if (!m || !String(m.time || "").startsWith(latestDay)) return;
        if (m.type === "sell" && !canSell) return;
        if (m.type !== "sell" && m.type !== "buy") return;

        const key = `${wb.code}:marker:${wb.timeframe}:${m.time}:${m.label}`;
        const mIdx = idxMap.get(m.time) ?? -1;
        const barsAgo = lastIdx >= 0 && mIdx >= 0 ? lastIdx - mIdx : 99;

        if (isInitial && barsAgo > 2) {
          // Historical marker from earlier today: seed into seenSet without ringing retroactively
          state.seenAlertKeys.add(key);
          return;
        }
        if (barsAgo <= 3) {
          fireIntradayAlert({
            date: latestDay,
            time: String(m.time).slice(11, 19) || new Date().toTimeString().slice(0, 8),
            code: wb.code,
            name: wb.name,
            signal_key: key,
            side: m.type,
            sound_kind: m.is_bull_trap && m.type === "sell" ? "bull_trap" : m.type,
            title: `[${wb.timeframe}] ${m.label}`,
            price: m.price,
            flow_tag: m.is_bull_trap ? "诱多假突破预警" : flowTag,
            reason: m.reason || "",
          });
        }
      });
    }

    // 2. Evaluate actionable live MACD prompt transitions (only on live ticks or active sell/buy/hold)
    const ap = wb.action_prompt || {};
    const slot = halfHourSlot(ts);
    if (!isInitial) {
      if (ap.tone === "sell" && canSell) {
        fireIntradayAlert({
          date: tradeDay,
          code: wb.code,
          name: wb.name,
          signal_key: `${wb.code}:prompt:${tradeDay}:sell:${slot}`,
          side: "sell",
          title: ap.title || "5m冲高减弱 · 留意反T高抛",
          price: Number(q.price || 0) || null,
          flow_tag: flowTag,
          reason: (ap.bullets || [])[1] || (ap.bullets || [])[0] || "",
        });
      } else if (ap.tone === "buy") {
        fireIntradayAlert({
          date: tradeDay,
          code: wb.code,
          name: wb.name,
          signal_key: `${wb.code}:prompt:${tradeDay}:buy:${slot}`,
          side: "buy",
          title: ap.title || "5m企稳抽脚 · 留意低吸/接回",
          price: Number(q.price || 0) || null,
          flow_tag: flowTag,
          reason: (ap.bullets || [])[1] || (ap.bullets || [])[0] || "",
        });
      } else if (ap.tone === "hold" && wb.trend_guard?.active) {
        fireIntradayAlert({
          date: tradeDay,
          code: wb.code,
          name: wb.name,
          signal_key: `${wb.code}:prompt:${tradeDay}:hold:${slot}`,
          side: "warn",
          title: ap.title || "触发单边上涨保护 · 勿过早卖飞",
          price: Number(q.price || 0) || null,
          flow_tag: flowTag,
          reason: wb.trend_guard.detail || "",
        });
      }
    }

    // 3. Evaluate Dual-Engine flow & IOPV alerts
    evaluateLiveFlowAndIopvAlerts(wb);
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
        const planEvery = state.refreshMs <= 2500 ? 2 : 1; // 4s on 2s mode, 5s on 5s mode
        const tasks = [];
        if (state.tickCounter % fullEvery === 0) {
          tasks.push(loadWorkbench(true));
        } else {
          tasks.push(loadFastLiveTick());
        }
        if (state.tickCounter % planEvery === 0) {
          tasks.push(loadDailyPlan(false));
        }
        await Promise.all(tasks);
      } else if (state.activeTab === "huijin") {
        const d = await apiJson("/api/national-team/live", {}, 12000);
        state.nationalTeam = d;
        renderNationalTeam(d);
      } else if (state.activeTab === "market") {
        const d = await apiJson("/api/market-scan/live", {}, 12000);
        state.marketScan = d.sectors || [];
        renderMarketRiskClimate(d.risk_appetite);
        renderMarketScan();
      }
      const elapsed = Math.round(performance.now() - t0);
      const nowStr = new Date().toTimeString().slice(0, 8);
      $("liveDot").className = "live-dot active";
      $("liveStatusText").textContent = `${state.refreshMs / 1000}s · ${nowStr} · ${elapsed}ms`;
      $("liveStatusText").title = "盘中实时数据连接正常";
    } catch (err) {
      console.warn("Live poll tick warning:", err);
      const msg = String(err?.message || err || "未知错误");
      let shortMsg = "重连中";
      if (msg.includes("超时")) shortMsg = "接口超时(重连中)";
      else if (msg.includes("Failed to fetch") || msg.includes("NetworkError")) shortMsg = "本地服务断开(重连中)";
      else if (msg.startsWith("HTTP ")) shortMsg = `${msg.slice(0, 9)}(重连中)`;
      else shortMsg = `异常:${msg.slice(0, 14)}`;
      $("liveDot").className = "live-dot";
      $("liveStatusText").textContent = shortMsg;
      $("liveStatusText").title = `最近报错：${msg}（点击「接口诊断」查看上游详情）`;
    } finally {
      state.inFlight = false;
      scheduleNextPoll();
    }
  }

  async function loadFastLiveTick() {
    const code = state.activeCode || "159558";
    const tick = await apiJson(`/api/live-tick/${code}`, {}, 8000);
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
    evaluateLiveFlowAndIopvAlerts(state.workbench);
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
    } else if (tab === "archive") {
      loadArchiveList();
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

  function renderBullTrapRadar(radar) {
    const strip = $("bullTrapRadarStrip");
    if (!strip) return;
    if (!radar || !radar.factors) {
      strip.classList.add("hidden");
      return;
    }
    strip.classList.remove("hidden");
    const tone = radar.tone || "neutral";
    strip.className = `bt-radar-strip tone-${tone}`;

    const badge = $("btRadarBadge");
    if (badge) {
      badge.textContent = radar.badge || "--";
      const bCls = tone === "danger" ? "warn" : tone === "shield" ? "bull" : tone === "warn" ? "warm" : "neutral";
      badge.className = `diag-badge ${bCls}`;
    }
    const meta = $("btRadarMeta");
    if (meta) {
      meta.textContent = `触发门槛 ≥${radar.threshold || 75}分 · 放量≥15%护盾${radar.bar_time ? ` · ${radar.bar_time}` : ""}`;
    }
    const grid = $("btRadarFactors");
    if (grid) {
      grid.innerHTML = (radar.factors || [])
        .map(
          (f) => `
          <div class="bt-factor-chip tone-${escHtml(f.tone || "neutral")}">
            <div class="bt-f-head">
              <strong>${escHtml(f.name || "")}</strong>
              <span class="bt-f-pts num">${escHtml(f.pts || "")}</span>
            </div>
            <div class="muted">${escHtml(f.value || "--")}</div>
          </div>`
        )
        .join("");
    }
    const sumEl = $("btRadarSummary");
    if (sumEl) sumEl.textContent = radar.summary || "";
  }

  function renderWorkbench(d) {
    renderQuoteStrip(d);
    renderBullTrapRadar(d.bull_trap_radar);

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

    renderWorkbenchHuijinStrip(d.huijin_regime, d.daily_trend_context);
    renderKlineChart(d);
    if (d.capital_flow) renderCapitalFlow(d.capital_flow);
    evaluateWorkbenchAlerts(d);
  }

  function renderWorkbenchHuijinStrip(ra, dtc) {
    const strip = $("huijinRegimeStrip");
    if (!strip) return;
    if (!ra && !dtc) {
      strip.classList.add("hidden");
      return;
    }
    strip.classList.remove("hidden");
    const tone = dtc?.combined_tone || ra?.tone || "neutral";
    strip.className = `huijin-climate-strip tone-${tone}`;

    const regBadge = $("hcRegimeBadge");
    regBadge.textContent = ra ? ra.label : "汇金加载中";
    regBadge.className = `diag-badge ${ra?.tone || "neutral"}`;

    const combBadge = $("hcCombinedBadge");
    combBadge.textContent = dtc?.combined_tag || "--";
    combBadge.className = `diag-badge ${dtc?.combined_tone || "neutral"}`;

    if (ra) {
      $("hcMetricsLine").textContent =
        `汇金总水位 ${fmtNum(ra.waterline_pct, 1)}%（近2年 ${fmtNum(ra.waterline_2y_pctile, 0)}% 分位，近20日 ${fmtSigned(ra.level_delta_20d_pct, 1, "pct")}）` +
        ` ｜ 中小成长占比 ${fmtNum(ra.growth_weight_pct, 1)}%（较年报 ${fmtSigned(ra.growth_delta_vs_base_pct, 1, "pct")}，近20日 ${fmtSigned(ra.growth_delta_20d_pct, 1, "pct")}）` +
        ` ｜ 近5日份额流 ${fmtSigned(ra.confirmed_flow_5d_yi, 1, "亿")}`;
    } else {
      $("hcMetricsLine").textContent = "--";
    }
    $("hcSummaryLine").textContent = dtc?.combined_summary || ra?.daily_trend_guidance || "--";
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
      ? `主力净流入 ${eb.inflow_count} / 净流出 ${eb.outflow_count}${eb.data_source ? ` · ${eb.data_source}` : ""}`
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
        const isTrap = Boolean(m.is_bull_trap);
        const color = isTrap && isSell ? "#b45309" : isSell ? "#127c56" : isInfo ? "#8b6914" : "#c43131";
        return {
          name: m.label,
          coord: [idx, m.price],
          value: m.label,
          itemStyle: { color },
          symbol: isInfo ? "circle" : "pin",
          symbolSize: isInfo ? 14 : isTrap ? 44 : 38,
          symbolRotate: isSell ? 0 : 180,
          label: {
            show: true,
            position: isSell ? "top" : "bottom",
            formatter: m.label,
            fontSize: isTrap ? 11 : 10,
            fontWeight: isTrap ? "bold" : "normal",
            color,
            backgroundColor: isTrap ? "#fffbeb" : "rgba(255,255,255,0.92)",
            borderColor: color,
            borderWidth: isTrap ? 1.6 : 1,
            borderRadius: 3,
            padding: [2, 5],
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

    const planMarkLines = [];
    if (d.ai_plan) {
      if (d.ai_plan.key_defense_price) {
        planMarkLines.push({
          yAxis: Number(d.ai_plan.key_defense_price),
          name: "AI波段防守线",
          lineStyle: { color: "#127c56", width: 1.5, type: "dashed" },
          label: { formatter: `AI防守线 ${Number(d.ai_plan.key_defense_price).toFixed(3)}`, color: "#127c56", fontSize: 10, position: "insideEndBottom" },
        });
      }
      if (d.ai_plan.key_target_price) {
        planMarkLines.push({
          yAxis: Number(d.ai_plan.key_target_price),
          name: "AI波段目标位",
          lineStyle: { color: "#c43131", width: 1.5, type: "dashed" },
          label: { formatter: `AI目标位 ${Number(d.ai_plan.key_target_price).toFixed(3)}`, color: "#c43131", fontSize: 10, position: "insideEndTop" },
        });
      }
    }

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
            markLine: planMarkLines.length ? { symbol: ["none", "none"], silent: true, data: planMarkLines } : undefined,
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
        <div class="kpi-sub">近20日 ${fmtSigned(ps.level_delta_20d_pct, 1, "pct")} · 近1年 ${fmtSigned(ps.level_delta_1y_pct, 1, "pct")}</div>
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

    // Render Risk-Appetite Climate card + Huijin Charts
    renderNtRiskAppetiteCard(d.risk_appetite);
    renderNtWeightBarChart(ps.group_allocation || []);
    renderNtHistoryChart(ps);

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

  function renderNtHistoryChart(ps) {
    const chart = ensureChart("ntHist", "ntHistoryChart");
    if (!chart || !ps) return;
    const span = state.ntHistSpan || "20d";
    const hist =
      span === "2y"
        ? ps.history_2y || ps.history_1y || ps.history_20d || []
        : span === "1y"
        ? ps.history_1y || ps.history_20d || []
        : ps.history_20d || [];
    if (!hist.length) return;

    const spanLabel = span === "2y" ? "近2年(周频)" : span === "1y" ? "近1年(周频)" : "近20日(日频)";
    const firstD = hist[0].date;
    const lastD = hist[hist.length - 1].date;
    if ($("ntHistTitle")) {
      $("ntHistTitle").textContent = `汇金总仓位水位 & 内部结构演变 · ${spanLabel}`;
    }
    if ($("ntHistSubtitle")) {
      $("ntHistSubtitle").textContent = `${firstD} ~ ${lastD}（共${hist.length}期）｜恒定2025年末价格剔除涨跌干扰，右轴叠加沪深300ETF(510300)直观对照大盘相关性`;
    }

    const dates = hist.map((h) => (span === "20d" ? h.date.slice(5) : h.date.slice(2)));
    const isLongSpan = span !== "20d";

    if (state.ntHistMode === "level") {
      const levels = hist.map((h) => h.position_level_pct);
      const hs300 = hist.map((h) => h.hs300_price ?? null);
      const maxAbsFlow = Math.max(10, ...hist.map((h) => Math.abs(Number(h.est_huijin_flow_yi || 0))));
      const flows = hist.map((h) => ({
        value: h.est_huijin_flow_yi,
        itemStyle: { color: h.est_huijin_flow_yi >= 0 ? "rgba(196,49,49,0.42)" : "rgba(18,124,86,0.42)" },
      }));

      chart.setOption(
        {
          animation: false,
          tooltip: {
            trigger: "axis",
            backgroundColor: "rgba(28,27,24,0.94)",
            textStyle: { color: "#fff", fontSize: 12 },
            formatter: (params) => {
              const idx = params?.[0]?.dataIndex ?? 0;
              const h = hist[idx];
              if (!h) return "";
              return [
                `<strong>${h.date}</strong>`,
                `汇金总仓位水位：<strong>${fmtNum(h.position_level_pct, 1)}%</strong>（2025年末=100%）`,
                `估算核心宽基市值：${Number(h.est_total_mv_yi || 0).toLocaleString()} 亿`,
                `沪深300ETF(510300)：<strong>${fmtNum(h.hs300_price, 3)}</strong>`,
                `当期估算净申赎：${fmtSigned(h.est_huijin_flow_yi, 1, " 亿")}`,
              ].join("<br/>");
            },
          },
          legend: { top: 0, textStyle: { fontSize: 11, color: "#6c675e" } },
          grid: { left: 50, right: 50, top: 34, bottom: 28 },
          dataZoom: isLongSpan ? [{ type: "inside", start: 0, end: 100 }] : [],
          xAxis: { type: "category", data: dates, axisLabel: { fontSize: 10, color: "#6c675e" } },
          yAxis: [
            { type: "value", scale: true, name: "总仓位水位%", nameTextStyle: { fontSize: 10 }, splitLine: { lineStyle: { color: "#eee8dc" } }, axisLabel: { fontSize: 10, formatter: "{value}%" } },
            { type: "value", scale: true, name: "沪深300(510300)", nameTextStyle: { fontSize: 10, color: "#1f4e79" }, splitLine: { show: false }, axisLabel: { fontSize: 10, color: "#1f4e79" } },
            { type: "value", show: false, min: -maxAbsFlow * 4.2, max: maxAbsFlow * 4.2 },
          ],
          series: [
            {
              name: "汇金总仓位水位%(左)",
              type: "line",
              yAxisIndex: 0,
              data: levels,
              smooth: true,
              showSymbol: !isLongSpan,
              lineStyle: { width: 2.3, color: "#1c1b18" },
              itemStyle: { color: "#1c1b18" },
              areaStyle: { color: "rgba(28,27,24,0.06)" },
            },
            {
              name: "沪深300ETF(右)",
              type: "line",
              yAxisIndex: 1,
              data: hs300,
              smooth: true,
              showSymbol: false,
              lineStyle: { width: 1.8, type: "dashed", color: "#1f4e79" },
              itemStyle: { color: "#1f4e79" },
            },
            {
              name: isLongSpan ? "当周估算净流(亿)" : "当日估算净流(亿)",
              type: "bar",
              yAxisIndex: 2,
              barMaxWidth: 14,
              data: flows,
            },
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
          dataZoom: isLongSpan ? [{ type: "inside", start: 0, end: 100 }] : [],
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

  function renderNtRiskAppetiteCard(ra) {
    const panel = $("ntRiskAppetitePanel");
    if (!panel) return;
    if (!ra) {
      panel.classList.add("hidden");
      return;
    }
    panel.classList.remove("hidden");
    panel.className = `panel risk-climate-panel tone-${ra.tone || "neutral"}`;
    const badge = $("ntRaBadge");
    badge.textContent = ra.label || "--";
    badge.className = `diag-badge ${ra.tone || "neutral"}`;
    $("ntRaLevel").textContent = `风险偏好：${ra.risk_appetite_level || "--"}`;
    $("ntRaStyleTilt").textContent = `中小成长占比 ${fmtNum(ra.growth_weight_pct, 1)}%（较年报 ${fmtSigned(ra.growth_delta_vs_base_pct, 1, "pct")}）vs 蓝筹权重 ${fmtNum(ra.bluechip_weight_pct, 1)}%`;
    $("ntRaSummary").textContent = ra.summary || "--";
    $("ntRaDailyGuidance").textContent = ra.daily_trend_guidance || "--";
    $("ntRaTHint").textContent = ra.t_discipline_hint || "--";
  }

  function renderMarketRiskClimate(ra) {
    const panel = $("marketRiskClimatePanel");
    if (!panel) return;
    if (!ra) {
      panel.classList.add("hidden");
      return;
    }
    panel.classList.remove("hidden");
    panel.className = `panel risk-climate-panel tone-${ra.tone || "neutral"}`;
    const badge = $("mkRaBadge");
    badge.textContent = ra.label || "--";
    badge.className = `diag-badge ${ra.tone || "neutral"}`;
    $("mkRaMetrics").textContent =
      `总水位 ${fmtNum(ra.waterline_pct, 1)}%（2年${fmtNum(ra.waterline_2y_pctile, 0)}%分位 · 20日${fmtSigned(ra.level_delta_20d_pct, 1, "pct")}）｜ 中小成长占比 ${fmtNum(ra.growth_weight_pct, 1)}%（20日${fmtSigned(ra.growth_delta_20d_pct, 1, "pct")}）`;
    $("mkRaGuidance").textContent = `${ra.daily_trend_guidance || ""} ｜ ${ra.t_discipline_hint || ""}`;
  }

  /* ==================== MARKET SCAN VIEW ==================== */
  async function loadMarketScan(forceRefresh = false) {
    const d = await apiJson(`/api/market-scan?refresh=${forceRefresh ? "true" : "false"}`);
    state.marketScan = d.sectors || [];
    renderMarketRiskClimate(d.risk_appetite);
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

  /* ==================== ARCHIVE & DAILY REVIEW JOURNAL VIEW ==================== */
  async function loadArchiveList(selectDate = null) {
    try {
      const res = await apiJson("/api/archive/list");
      state.archiveDates = res.dates || [];
      $("archiveListCount").textContent = `${state.archiveDates.length} 天`;
      renderArchiveDateList();

      const target =
        selectDate ||
        (state.activeArchiveDate && state.archiveDates.some((x) => x.date === state.activeArchiveDate)
          ? state.activeArchiveDate
          : state.archiveDates[0]?.date || null);
      if (target) {
        await loadArchiveDay(target);
      } else {
        renderArchiveEmpty();
      }
    } catch (err) {
      $("archiveDateList").innerHTML = `<div class="muted small">加载归档列表失败：${escHtml(err.message)}</div>`;
    }
  }

  function renderArchiveDateList() {
    const box = $("archiveDateList");
    if (!state.archiveDates.length) {
      box.innerHTML = `<div class="muted small">尚无历史归档，点击上方「立即归档今日数据」即可生成第一份每日完整档案。</div>`;
      return;
    }
    box.innerHTML = state.archiveDates
      .map((d) => {
        const isActive = d.date === state.activeArchiveDate;
        const badges = [];
        if (d.has_national_team) badges.push('<span class="arch-badge ok">汇金</span>');
        if (d.has_capital_flow) badges.push('<span class="arch-badge ok">资金流</span>');
        if (d.has_intraday_5m) badges.push('<span class="arch-badge ok">5mK线</span>');
        if (d.alerts_count > 0) badges.push(`<span class="arch-badge alert">提醒${d.alerts_count}条</span>`);
        if (d.has_note) badges.push(`<span class="arch-badge note">复盘·${escHtml(d.note_rating || "已写")}</span>`);

        const metaParts = [];
        if (d.huijin_position_level_pct !== null && d.huijin_position_level_pct !== undefined) {
          metaParts.push(`水位 ${fmtNum(d.huijin_position_level_pct, 1)}%`);
        }
        if (d.nt_score !== null && d.nt_score !== undefined) {
          metaParts.push(`雷达 ${d.nt_score}分`);
        }
        const raLine = d.risk_appetite_label
          ? `<div class="small muted" style="margin-top:3px;">风偏：${escHtml(d.risk_appetite_label)}</div>`
          : "";
        return `
          <div class="archive-date-card ${isActive ? "active" : ""}" data-date="${escHtml(d.date)}">
            <div class="wl-row">
              <strong class="num">${escHtml(d.date)}</strong>
              <span class="muted small num">${metaParts.join(" · ") || "基础档案"}</span>
            </div>
            ${raLine}
            <div class="archive-badges">${badges.join("") || '<span class="arch-badge">仅日志</span>'}</div>
          </div>`;
      })
      .join("");

    box.querySelectorAll(".archive-date-card").forEach((card) => {
      card.addEventListener("click", () => loadArchiveDay(card.dataset.date));
    });
  }

  function renderArchiveEmpty() {
    $("exportArchiveLink").classList.add("hidden");
    $("archiveDayKpis").innerHTML = "";
    $("archiveDayAlertsBody").innerHTML = `<tr><td colspan="7" class="muted">暂无选中交易日</td></tr>`;
    $("archiveNtGroupsBody").innerHTML = `<tr><td colspan="6" class="muted">暂无选中交易日</td></tr>`;
    $("archiveFlowBody").innerHTML = `<tr><td colspan="7" class="muted">暂无选中交易日</td></tr>`;
  }

  async function loadArchiveDay(dateIso) {
    state.activeArchiveDate = dateIso;
    renderArchiveDateList();
    const bundle = await apiJson(`/api/archive/day/${dateIso}`);
    state.archiveBundle = bundle;
    renderArchiveDay(bundle);
  }

  function renderArchiveDay(b) {
    const day = b.date;
    const nt = b.national_team || null;
    const ps = nt?.position_structure || null;
    const rad = nt?.radar || null;
    const ra = nt?.risk_appetite || null;
    const cf = b.capital_flow || null;
    const alerts = b.alerts || [];
    const note = b.review_note || null;
    const m5 = b.intraday_5m_summary || null;

    const exp = $("exportArchiveLink");
    exp.href = `/api/archive/export/${day}`;
    exp.download = `etf_archive_${day}.json`;
    exp.classList.remove("hidden");

    const flowCount = cf?.etfs ? Object.keys(cf.etfs).length : 0;
    $("archiveDayKpis").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-label">复盘归档交易日</div>
        <div class="kpi-val num">${escHtml(day)}</div>
        <div class="kpi-sub">${ra ? `风偏：${escHtml(ra.label)}` : cf?.archived_at ? `归档于 ${escHtml(cf.archived_at)}` : "含历史客观记录"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">当日汇金总仓位水位</div>
        <div class="kpi-val num">${ps ? fmtNum(ps.total_position_level_pct, 1) + "%" : "--"}</div>
        <div class="kpi-sub">${ps ? `估算核心宽基 ${Number(ps.est_current_mv_yi || 0).toLocaleString()}亿` : "当日未归档汇金快照"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">当日国家队雷达分</div>
        <div class="kpi-val num ${rad && rad.score >= 50 ? "up" : ""}">${rad ? `${rad.score} / 100` : "--"}</div>
        <div class="kpi-sub">${rad ? `${escHtml(rad.level || "")} · ${escHtml(rad.direction || "")}` : "--"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">5分钟K线归档</div>
        <div class="kpi-val num">${m5 ? `${m5.rows} 根` : "未归档"}</div>
        <div class="kpi-sub">${m5 ? `${m5.etf_count}只ETF · ${m5.file_size_kb} KB (.csv.gz)` : "盘后点击归档自动压缩保存"}</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">盘中做T提醒 / 资金快照</div>
        <div class="kpi-val num">${alerts.length} 条 / ${flowCount} 只</div>
        <div class="kpi-sub">${note ? `复盘自评：${escHtml(note.rating)}` : "尚未填写复盘日志"}</div>
      </div>
    `;

    // Review note form
    $("archiveNoteTitle").textContent = `${day} 复盘与策略改进日志`;
    $("archiveNoteMeta").textContent = note
      ? `上次保存：${note.updated_at} ｜ 保存于 archive/review_notes/${day}.json`
      : `尚未记录 ${day} 的复盘日志，填写后点击「保存复盘日志」将永久存入仓库 archive/review_notes/${day}.json`;
    $("noteRating").value = note?.rating || "正常";
    $("noteMarket").value = note?.market_summary || "";
    $("noteTReview").value = note?.t_review || "";
    $("noteImprovements").value = note?.improvements || "";

    // Alerts table
    $("archiveAlertsMeta").textContent = `共 ${alerts.length} 条盘中触发记录`;
    $("archiveDayAlertsBody").innerHTML = alerts.length
      ? alerts
          .map(
            (a) => `
          <tr>
            <td class="num"><strong>${escHtml(a.time || "--")}</strong></td>
            <td><strong>${escHtml(a.code)}</strong> <span class="muted">${escHtml(a.name || "")}</span></td>
            <td>${sidePillHtml(a.side)}</td>
            <td><strong>${escHtml(a.title)}</strong></td>
            <td class="num">${a.price !== null && a.price !== undefined ? fmtNum(a.price, 3) : "--"}</td>
            <td class="small">${escHtml(a.flow_tag || "--")}</td>
            <td class="small muted">${escHtml(a.reason || "")}</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="7" class="muted">当日无盘中做T提醒记录</td></tr>`;

    // Huijin group snapshot table
    const groups = ps?.group_allocation || [];
    $("archiveNtMeta").textContent = ps
      ? `总水位 ${fmtNum(ps.total_position_level_pct, 1)}% · 2025年末基准 ${Number(ps.base_total_mv_yi || 0).toLocaleString()}亿`
      : "当日无汇金归档快照";
    $("archiveNtGroupsBody").innerHTML = groups.length
      ? groups
          .map(
            (g) => `
          <tr>
            <td><strong>${escHtml(g.group)}</strong></td>
            <td class="num">${Number(g.current_mv_yi || 0).toLocaleString()}</td>
            <td class="num muted">${fmtNum(g.base_weight_pct, 2)}%</td>
            <td class="num"><strong>${fmtNum(g.current_weight_pct, 2)}%</strong></td>
            <td class="num ${clsChg(g.weight_delta_vs_base_pct)}">${fmtSigned(g.weight_delta_vs_base_pct, 2, "pct")}</td>
            <td class="num ${g.position_level_pct >= 100 ? "up" : "down"}">${fmtNum(g.position_level_pct, 1)}%</td>
          </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted">当日无汇金占总仓位快照</td></tr>`;

    // Capital Flow snapshot table
    const flowEtfs = cf?.etfs ? Object.values(cf.etfs) : [];
    $("archiveFlowMeta").textContent = flowEtfs.length ? `已归档 ${flowEtfs.length} 只持仓/自选ETF双引擎快照` : "当日无资金流快照";
    $("archiveFlowBody").innerHTML = flowEtfs.length
      ? flowEtfs
          .map((item) => {
            const snap = item.live_snapshot || {};
            const ea = snap.engine_a || {};
            const eb = snap.engine_b || {};
            const diag = snap.diagnosis || {};
            return `
              <tr>
                <td><strong>${escHtml(item.code)}</strong> ${escHtml(item.name || "")}</td>
                <td><span class="diag-badge ${escHtml(diag.tone || "neutral")}">${escHtml(diag.tag || "--")}</span></td>
                <td class="num ${clsChg(ea.premium_pct)}">${ea.premium_pct !== null && ea.premium_pct !== undefined ? fmtPct(ea.premium_pct) : "--"}</td>
                <td class="num">${fmtNum(ea.active_buy_ratio_pct, 1)}%</td>
                <td class="num ${clsChg(eb.main_net_wan)}">${fmtSigned(eb.main_net_wan, 1)}</td>
                <td class="num ${clsChg(ea.etf_main_net_wan)}">${fmtSigned(ea.etf_main_net_wan, 1)}</td>
                <td class="small muted">${escHtml(diag.summary || "")}</td>
              </tr>`;
          })
          .join("")
      : `<tr><td colspan="7" class="muted">当日无双引擎资金穿透归档</td></tr>`;
  }

  async function runDailyArchiveNow() {
    const btn = $("runArchiveBtn");
    const banner = $("archiveStatusBanner");
    btn.disabled = true;
    btn.textContent = "正在归档（汇金+资金流+5mK线）…";
    banner.classList.add("hidden");
    banner.classList.remove("err");
    try {
      const res = await apiJson("/api/archive/run", { method: "POST" });
      const s = res.summary || {};
      banner.textContent = `✅ 已完成 ${s.trade_date} 全量客观数据归档：汇金总仓位水位 ${fmtNum(s.huijin_position_level_pct, 1)}%，五维雷达 ${s.national_team_score} 分，保存 ${s.m5_rows_saved} 根5mK线、${s.flow_etfs_saved} 只自选双引擎资金快照、${s.alerts_count} 条盘中提醒。`;
      banner.classList.remove("hidden");
      await loadArchiveList(s.trade_date);
    } catch (err) {
      banner.textContent = `归档失败：${err.message}`;
      banner.classList.add("err");
      banner.classList.remove("hidden");
    } finally {
      btn.disabled = false;
      btn.textContent = "立即归档今日数据";
    }
  }

  async function saveArchiveNote() {
    const day = state.activeArchiveDate;
    if (!day) {
      alert("请先选择或归档一个交易日");
      return;
    }
    const btn = $("saveNoteBtn");
    btn.disabled = true;
    btn.textContent = "保存中…";
    try {
      const payload = {
        rating: $("noteRating").value,
        market_summary: $("noteMarket").value,
        t_review: $("noteTReview").value,
        improvements: $("noteImprovements").value,
      };
      const res = await apiJson(`/api/archive/note/${day}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      $("archiveNoteMeta").textContent = `✅ 已保存于 ${res.note?.updated_at || "刚刚"} ｜ archive/review_notes/${day}.json`;
      await loadArchiveList(day);
    } catch (err) {
      alert(`保存复盘日志失败：${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "保存复盘日志";
    }
  }

  /* ==================== EVENTS & INIT ==================== */
  function bindEvents() {
    // Unlock browser AudioContext smoothly on first user interaction anywhere
    const onceUnlock = () => {
      unlockAudio();
      window.removeEventListener("pointerdown", onceUnlock);
    };
    window.addEventListener("pointerdown", onceUnlock, { passive: true });

    $("audioToggleBtn").addEventListener("click", () => {
      state.audioEnabled = !state.audioEnabled;
      localStorage.setItem("etf_t_audio_enabled", state.audioEnabled ? "true" : "false");
      syncAudioUi();
      if (state.audioEnabled) {
        unlockAudio();
        playAlertSound("test");
      }
    });

    $("audioTestBtn").addEventListener("click", () => {
      unlockAudio();
      playAlertSound("test");
      showToast(
        "buy",
        "做T提示音试听成功",
        "高抛/诱多为下行三音，低吸/接回为上行三音，折溢价/单边保护为双脉冲提示音。"
      );
    });

    $("clearLocalAlertSeenBtn").addEventListener("click", () => {
      state.seenAlertKeys.clear();
      showToast("info", "已重置本地去重缓存", "下次刷新检测到活跃做T信号时将重新响铃提示。");
    });

    if ($("jumpHuijinBtn")) {
      $("jumpHuijinBtn").addEventListener("click", () => switchTab("huijin"));
    }
    if ($("mkJumpHuijinBtn")) {
      $("mkJumpHuijinBtn").addEventListener("click", () => switchTab("huijin"));
    }

    document.querySelectorAll(".tab-btn").forEach((b) => {
      b.addEventListener("click", () => switchTab(b.dataset.tab));
    });

    document.querySelectorAll("#refreshFreqBtns .freq-btn").forEach((b) => {
      b.addEventListener("click", () => setRefreshFreq(Number(b.dataset.ms)));
    });

    if ($("pipFloatBtn")) {
      $("pipFloatBtn").addEventListener("click", async () => {
        if (!("documentPictureInPicture" in window)) {
          showToast(
            "info",
            "建议使用 Windows 独立桌面悬浮窗",
            "当前浏览器不支持网页画中画，请直接双击项目根目录的 start_desktop_float.bat 或运行 python scripts/run_float.py（支持双击隐藏为角落小圆点）。"
          );
          return;
        }
        try {
          const pipWin = await window.documentPictureInPicture.requestWindow({ width: 580, height: 220 });
          pipWin.document.title = "ETF做T置顶悬浮窗（双击关闭）";
          pipWin.document.body.style.cssText =
            "margin:0;background:#15181e;color:#eef1f6;font-family:-apple-system,'Microsoft YaHei UI',sans-serif;font-size:12px;user-select:none;";
          const rootEl = pipWin.document.createElement("div");
          rootEl.style.cssText = "padding:8px 10px;";
          rootEl.innerHTML = `<div style="color:#8e98ab;">正在加载实时做T点位…</div>`;
          pipWin.document.body.appendChild(rootEl);
          pipWin.document.body.addEventListener("dblclick", () => pipWin.close());

          const renderPip = async () => {
            if (pipWin.closed) return;
            try {
              const feed = await apiJson("/api/float-feed", {}, 8000);
              const rowsHtml = (feed.items || [])
                .map((it) => {
                  const tl = it.t_levels || {};
                  const chgCol = it.pct_chg > 0 ? "#ff5c5c" : it.pct_chg < 0 ? "#28c784" : "#eef1f6";
                  const sellTxt = tl.sell_price != null ? `卖 ${Number(tl.sell_price).toFixed(3)} (${fmtPct(tl.sell_dist_pct, 1)})` : tl.sell_label || "空仓不卖";
                  const buyTxt = tl.buy_price != null ? `买 ${Number(tl.buy_price).toFixed(3)} (${fmtPct(tl.buy_dist_pct, 1)})` : "--";
                  const sigTxt = it.signal ? it.signal.badge : it.m5_status || "待机";
                  return `<tr style="border-bottom:1px solid #262c38;">
                    <td style="padding:5px 4px;font-weight:700;">${escHtml(it.code)} ${escHtml(String(it.name || "").slice(0, 6))}</td>
                    <td style="padding:5px 4px;text-align:right;font-family:Consolas,monospace;color:${chgCol};font-weight:700;">${fmtNum(it.price, 3)} ${fmtPct(it.pct_chg)}</td>
                    <td style="padding:5px 4px;text-align:right;font-family:Consolas,monospace;color:#28c784;">${escHtml(sellTxt)}</td>
                    <td style="padding:5px 4px;text-align:right;font-family:Consolas,monospace;color:#ff5c5c;">${escHtml(buyTxt)}</td>
                    <td style="padding:5px 4px;color:${it.signal ? "#f5b942" : "#8e98ab"};">${escHtml(sigTxt)}</td>
                  </tr>`;
                })
                .join("");
              rootEl.innerHTML = `
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;color:#8e98ab;font-size:11px;">
                  <span><strong style="color:#eef1f6;">ETF做T置顶小窗</strong> · ${escHtml(feed.huijin_short || "")}</span>
                  <span>${escHtml(feed.updated_at || "")} · 双击隐藏</span>
                </div>
                <table style="width:100%;border-collapse:collapse;font-size:12px;">
                  <tbody>${rowsHtml || '<tr><td style="color:#8e98ab;">暂无自选标的</td></tr>'}</tbody>
                </table>`;
            } catch (err) {
              rootEl.innerHTML = `<div style="color:#ff5c5c;">拉取失败：${escHtml(err?.message || err)}</div>`;
            }
          };
          await renderPip();
          const pipTimer = setInterval(() => {
            if (pipWin.closed) {
              clearInterval(pipTimer);
              return;
            }
            renderPip();
          }, Math.max(2000, state.refreshMs || 5000));
          pipWin.addEventListener("pagehide", () => clearInterval(pipTimer));
        } catch (err) {
          showToast("warn", "弹出悬浮小窗失败", String(err?.message || err));
        }
      });
    }

    if ($("diagBtn")) {
      $("diagBtn").addEventListener("click", async () => {
        const btn = $("diagBtn");
        btn.disabled = true;
        btn.textContent = "诊断中…";
        try {
          const d = await apiJson("/api/diagnostics", {}, 12000);
          const proxyTag = d.proxy_env_detected
            ? d.direct_bypass_active
              ? "检测到本机代理（已自动直连绕过）"
              : "代理模式"
            : "无系统代理（直连）";
          const items = (d.sources || [])
            .map((s) => `${s.label}: ${s.ok ? `正常(${s.latency_ms}ms)` : `失败(${s.error || "超时"})`}`)
            .join(" ｜ ");
          showToast(d.all_core_ok ? "buy" : "warn", `接口诊断 · ${proxyTag}`, items);
        } catch (err) {
          showToast("warn", "接口诊断失败", String(err?.message || err));
        } finally {
          btn.disabled = false;
          btn.textContent = "接口诊断";
        }
      });
    }

    $("refreshBtn").addEventListener("click", async () => {
      await loadPortfolio();
      if (state.activeTab === "macd") {
        await Promise.all([loadWorkbench(true), loadDailyPlan(false)]);
        if (state.multiDayOpen) await loadMultiDayFlow(true);
      }
      if (state.activeTab === "huijin") await loadNationalTeam(true);
      if (state.activeTab === "market") await loadMarketScan(true);
      if (state.activeTab === "archive") await loadArchiveList(state.activeArchiveDate);
    });

    if ($("syncAiPlanBtn")) {
      $("syncAiPlanBtn").addEventListener("click", () => syncDailyPlanNow());
    }
    if ($("toggleAiPlanBodyBtn")) {
      $("toggleAiPlanBodyBtn").addEventListener("click", () => {
        const body = $("aiPlanBody");
        if (!body) return;
        const hidden = body.classList.toggle("hidden");
        $("toggleAiPlanBodyBtn").textContent = hidden ? "展开" : "收起";
      });
    }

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

    $("ntHistSpanBtns").querySelectorAll(".tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.ntHistSpan = btn.dataset.span;
        $("ntHistSpanBtns").querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (state.nationalTeam?.position_structure) {
          renderNtHistoryChart(state.nationalTeam.position_structure);
        }
      });
    });

    $("ntHistModeBtns").querySelectorAll(".tf-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.ntHistMode = btn.dataset.mode;
        $("ntHistModeBtns").querySelectorAll(".tf-btn").forEach((b) => b.classList.toggle("active", b === btn));
        if (state.nationalTeam?.position_structure) {
          renderNtHistoryChart(state.nationalTeam.position_structure);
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

    $("runArchiveBtn").addEventListener("click", runDailyArchiveNow);
    $("saveNoteBtn").addEventListener("click", saveArchiveNote);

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
      await Promise.all([loadWorkbench(true), loadDailyPlan(false)]);
    });

    $("saveCashBtn").addEventListener("click", async () => {
      const cash = Number($("cashInput").value) || 0;
      await apiJson("/api/portfolio/account", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ available_cash: cash }),
      });
      await loadPortfolio();
      await Promise.all([loadWorkbench(true), loadDailyPlan(false)]);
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

  /* ==================== AI DAILY SWING BATTLE PLAN & 2S MONITOR ==================== */
  async function loadDailyPlan(syncNow = false) {
    try {
      const url = syncNow ? "/api/daily-plan?sync=true" : "/api/daily-plan";
      const plan = await apiJson(url, {}, 10000);
      state.dailyPlan = plan;
      renderDailyPlan(plan);
      // Fire unmistakable Web Audio + Toast + Alert Log whenever an AI Plan rule triggers live!
      (plan.triggered_signals || []).forEach((sig) => {
        if (!sig || !sig.signal_key) return;
        const aside = String(sig.action_side || sig.side || "buy");
        const soundKind = aside === "stop" ? "plan_stop" : aside === "sell" ? "plan_sell" : "plan_buy";
        fireIntradayAlert({
          date: plan.trade_date || todayIsoLocal(),
          code: sig.code,
          name: sig.name || "",
          signal_key: sig.signal_key,
          side: sig.side || "warn",
          sound_kind: soundKind,
          title: sig.title || sig.badge || "触发 AI 交易指引",
          price: sig.price ?? null,
          flow_tag: "AI每日指引",
          reason: sig.reason || "",
        });
      });
    } catch (err) {
      console.warn("Load daily plan warning:", err);
    }
  }

  async function syncDailyPlanNow() {
    const btn = $("syncAiPlanBtn");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "同步中…";
    }
    try {
      const res = await apiJson("/api/daily-plan/sync", { method: "POST" }, 15000);
      const syncMsg = res.sync?.last_message || "同步完成";
      if (res.plan) {
        state.dailyPlan = res.plan;
        renderDailyPlan(res.plan);
      }
      showToast(res.ok ? "buy" : "warn", "AI 交易指引同步", syncMsg);
      await loadWorkbench(false);
    } catch (err) {
      showToast("warn", "同步 AI 指引失败", String(err?.message || err));
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.textContent = "🔄 同步最新AI指引";
      }
    }
  }

  function renderDailyPlan(plan) {
    if (!plan || !$("aiPlanRegimeBox")) return;
    const mr = plan.market_regime || {};
    const sc = plan.summary_counts || {};
    const ss = plan.sync_state || {};
    const audit = plan.yesterday_audit || {};

    if ($("aiPlanDateBadge")) {
      $("aiPlanDateBadge").textContent = `${plan.trade_date || "--"} · ${plan.session_tag || "AI指引"}`;
    }
    if ($("aiPlanCapBadge")) {
      const cap = mr.position_cap_pct !== undefined && mr.position_cap_pct !== null ? `${mr.position_cap_pct}%` : "--";
      $("aiPlanCapBadge").textContent = `建议总仓位上限 ${cap}`;
    }
    if ($("aiPlanCountBadge")) {
      const tr = Number(sc.triggered || 0);
      const ap = Number(sc.approaching || 0);
      const tot = Number(sc.total_rules || 0);
      const badge = $("aiPlanCountBadge");
      badge.textContent = tr > 0 ? `⚡ 已触发 ${tr} 条!` : ap > 0 ? `⏳ 接近 ${ap} / ${tot} 条` : `${tot} 条监控中`;
      badge.className = `diag-badge ${tr > 0 ? "bull_dip" : ap > 0 ? "warm" : "neutral"}`;
    }
    if ($("aiPlanSyncMeta")) {
      const gen = plan.generated_at ? `指引生成 ${plan.generated_at}` : "";
      const syncAt = ss.last_sync_at ? ` · 远端同步 ${ss.last_sync_at}` : "";
      $("aiPlanSyncMeta").textContent = `${gen}${syncAt} · 实时评估 ${plan.evaluated_at || "--"}`;
    }

    const vp = plan.market_volume_pacing || null;
    if ($("aiPlanVolBadge")) {
      const vb = $("aiPlanVolBadge");
      if (vp && vp.short_badge) {
        vb.textContent = vp.short_badge;
        vb.className = `diag-badge ${vp.tone === "bull_expand" ? "bull_dip" : vp.heavyweight_veto ? "warn_high" : "neutral"}`;
        vb.title = vp.advice || "";
      } else {
        vb.textContent = "两市量能推演中…";
        vb.className = "diag-badge neutral";
      }
    }

    let volStripHtml = "";
    if (vp && Number(vp.projected_total_yi || 0) > 0) {
      const prefix = vp.is_projected ? "盘中实时推演全天" : "两市全天实际成交";
      const prevStr = vp.vs_prev_pct !== null && vp.vs_prev_pct !== undefined ? fmtPct(vp.vs_prev_pct, 1) : "--";
      const d5Str = vp.vs_5d_pct !== null && vp.vs_5d_pct !== undefined ? fmtPct(vp.vs_5d_pct, 1) : "--";
      const vetoTag = vp.heavyweight_veto
        ? `<span class="diag-badge warn_high" style="margin-left:6px;">⛔ 缩量否决大权重主升</span>`
        : vp.tone === "bull_expand"
        ? `<span class="diag-badge bull_dip" style="margin-left:6px;">🔥 放量支持权重主升</span>`
        : `<span class="diag-badge neutral" style="margin-left:6px;">平量结构轮动</span>`;
      volStripHtml = `
        <div class="vol-pacing-strip ${escHtml(vp.tone || "neutral")}">
          <div class="vol-pacing-top">
            <div>
              <strong>📊 两市量能推演：${prefix} <span class="num">${Number(vp.projected_total_wany || 0).toFixed(2)} 万亿</span></strong>
              ${vetoTag}
            </div>
            <div class="vol-pacing-nums num">
              <span>实时 ${Number(vp.live_total_yi || 0).toFixed(0)}亿 (沪${Number(vp.live_sh_yi || 0).toFixed(0)}/深${Number(vp.live_sz_yi || 0).toFixed(0)})</span>
              <span>较昨同期 ${prevStr}</span>
              <span>较5日同期 ${d5Str}</span>
            </div>
          </div>
          <div>${escHtml(vp.advice || "")}</div>
        </div>
      `;
    }

    const fc = plan.daily_forecast || {};
    let forecastHtml = "";
    if (fc.primary_path || fc.market_direction) {
      const rhythmHtml = (fc.intraday_rhythm || []).length
        ? `<div class="rhythm-grid">${(fc.intraday_rhythm || [])
            .map(
              (seg) =>
                `<div class="rhythm-cell"><strong>${escHtml(seg.window || "")}</strong><span>${escHtml(seg.view || "")}</span></div>`
            )
            .join("")}</div>`
        : "";
      const bs = fc.key_buy_sell_map || {};
      const bsHtml =
        bs.bull_trap_sell_zone || bs.ideal_buy_zone || bs.defense_stop_line
          ? `<div class="bs-map-grid">
              ${bs.bull_trap_sell_zone ? `<div class="bs-pill sell"><strong>🟢 合适卖点 / 诱多高抛区 (${escHtml(bs.code || "")})</strong><br/>${escHtml(bs.bull_trap_sell_zone)}</div>` : ""}
              ${bs.ideal_buy_zone ? `<div class="bs-pill buy"><strong>🔴 合适买点 / 低吸接回区 (${escHtml(bs.code || "")})</strong><br/>${escHtml(bs.ideal_buy_zone)}</div>` : ""}
              ${bs.defense_stop_line ? `<div class="bs-pill stop"><strong>⛔ 波段防守红线</strong><br/>${escHtml(bs.defense_stop_line)}</div>` : ""}
            </div>`
          : "";
      forecastHtml = `
        <div class="forecast-card">
          <div class="forecast-head">
            <strong>📈 今日行情走势预测：${escHtml(fc.market_direction || "--")}</strong>
            <span class="small muted">概率化情景推演 · 非绝对保证</span>
          </div>
          ${fc.primary_path ? `<div><strong>主路径推演：</strong>${escHtml(fc.primary_path)}</div>` : ""}
          ${fc.alt_path ? `<div class="muted small" style="margin-top:2px;"><strong>备选情景：</strong>${escHtml(fc.alt_path)}</div>` : ""}
          ${rhythmHtml}
          ${bsHtml}
        </div>
      `;
    }

    const overnightHtml = mr.overnight_note
      ? `<div class="muted" style="margin-top:4px;"><strong>隔夜/催化：</strong>${escHtml(mr.overnight_note)}</div>`
      : "";
    const auditHtml = audit.lesson
      ? `<div class="muted" style="margin-top:4px;"><strong>昨日复盘 (${escHtml(audit.prev_date || "--")} · ${escHtml(audit.verdict || "--")})：</strong>${escHtml(audit.lesson)}</div>`
      : "";
    $("aiPlanRegimeBox").innerHTML = `
      ${volStripHtml}
      ${forecastHtml}
      <div class="ai-plan-regime-meta">
        <span><strong>大盘与波段定调：</strong>${escHtml(mr.stance || "--")}</span>
        <span><strong>汇金风偏：</strong>${escHtml(mr.huijin_climate || "--")}</span>
      </div>
      <div>${escHtml(mr.summary || "暂无指引摘要")}</div>
      ${overnightHtml}
      ${auditHtml}
    `;

    const etfs = plan.etf_plans || [];
    const watchedSet = new Set((state.portfolio?.items || []).map((x) => x.code));
    if (!etfs.length) {
      $("aiPlanEtfsContainer").innerHTML = `<div class="muted small">当前无可执行 ETF 条件计划，点击右上角「同步最新AI指引」获取 Neon 盘后/盘前推送。</div>`;
      return;
    }

    const statusLabelMap = {
      triggered: "⚡ 满足条件 · 立即执行",
      approaching: "⏳ 接近触发区间",
      waiting: "盯盘等待中",
      waiting_open: "休市 / 等待开盘",
      blocked_t1: "T+1 / 空仓禁卖",
      disabled: "已暂停监控",
    };

    const etfsHtml = etfs
      .map((ep) => {
        const px = Number(ep.live_price || 0);
        const pct = Number(ep.live_pct_chg || 0);
        const inWatch = watchedSet.has(ep.code);
        const defTxt = ep.key_defense_price ? `防守红线 ${Number(ep.key_defense_price).toFixed(3)}` : "";
        const tgtTxt = ep.key_target_price ? `目标位 ${Number(ep.key_target_price).toFixed(3)}` : "";
        const rulesHtml = (ep.rules || [])
          .map((r) => {
            const st = r.status || "waiting";
            const sideCls = r.action_side === "sell" ? "side-sell" : r.action_side === "stop" ? "side-stop" : "side-buy";
            const checksHtml = (r.checks || [])
              .map(
                (ck) =>
                  `<span class="plan-check-chip ${ck.passed ? "ok" : "no"}" title="${escHtml(ck.detail || "")}">${ck.passed ? "✓" : "○"} ${escHtml(ck.name)}</span>`
              )
              .join("");
            const distTxt =
              r.distance_pct === 0
                ? `<strong class="up">已入价位区</strong>`
                : r.distance_pct !== null && r.distance_pct !== undefined
                ? `<span class="num muted">距触发 ${fmtPct(r.distance_pct, 2)}</span>`
                : "";
            return `
              <div class="plan-rule-card ${escHtml(st)} ${sideCls}">
                <div class="plan-rule-top">
                  <div>
                    <span class="plan-status-pill ${escHtml(st)} ${sideCls}">${escHtml(statusLabelMap[st] || st)}</span>
                    <strong style="margin-left:5px;">${escHtml(r.action_label || "")}</strong>
                    <span class="muted">(${escHtml(r.position_sizing || "")})</span>
                  </div>
                  <button class="btn btn-ghost btn-xs plan-toggle-btn" type="button"
                    data-code="${escHtml(ep.code)}" data-rule-id="${escHtml(r.id)}" data-next="${r.enabled ? "false" : "true"}">
                    ${r.enabled ? "暂停" : "启用"}
                  </button>
                </div>
                <div class="small"><strong>${escHtml(r.scenario || "")}</strong> ${distTxt}</div>
                <div class="plan-checks">${checksHtml}</div>
                <div class="small muted">${escHtml(r.rationale || "")}</div>
                ${r.invalidation ? `<div class="small" style="color:var(--warn);margin-top:3px;">红线：${escHtml(r.invalidation)}</div>` : ""}
              </div>`;
          })
          .join("");

        return `
          <div class="plan-etf-block">
            <div class="plan-etf-head">
              <div>
                <strong>${escHtml(ep.code)} ${escHtml(ep.name || "")}</strong>
                <span class="arch-badge ok" style="margin-left:6px;">${escHtml(ep.role || "观察")}</span>
                <span class="arch-badge" style="margin-left:4px;">${escHtml(ep.swing_bias || "--")}</span>
                <span class="num ${clsChg(pct)}" style="margin-left:8px;font-weight:700;">${px > 0 ? `${px.toFixed(3)} (${fmtPct(pct)})` : "--"}</span>
                <span class="muted small" style="margin-left:8px;">${escHtml([defTxt, tgtTxt].filter(Boolean).join(" ｜ "))}</span>
              </div>
              <div style="display:flex;gap:6px;">
                <button class="btn btn-ghost btn-xs plan-focus-btn" type="button" data-code="${escHtml(ep.code)}">切到K线</button>
                ${
                  inWatch
                    ? ""
                    : `<button class="btn btn-xs btn-primary plan-add-watch-btn" type="button" data-code="${escHtml(ep.code)}" data-name="${escHtml(ep.name || "")}">+加入自选盯盘</button>`
                }
              </div>
            </div>
            <div class="plan-etf-advice">${escHtml(ep.holding_advice || "")}</div>
            <div class="plan-rules-grid">${rulesHtml}</div>
          </div>`;
      })
      .join("");

    if (etfsHtml === state.lastPlanEtfsHtml) return;
    state.lastPlanEtfsHtml = etfsHtml;
    $("aiPlanEtfsContainer").innerHTML = etfsHtml;

    // Bind dynamic buttons
    $("aiPlanEtfsContainer").querySelectorAll(".plan-toggle-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await apiJson("/api/daily-plan/rule/toggle", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              code: btn.dataset.code,
              rule_id: btn.dataset.ruleId,
              enabled: btn.dataset.next === "true",
            }),
          });
          if (res.plan) renderDailyPlan(res.plan);
        } catch (err) {
          showToast("warn", "切换规则状态失败", String(err?.message || err));
        }
      });
    });

    $("aiPlanEtfsContainer").querySelectorAll(".plan-focus-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        state.activeCode = btn.dataset.code;
        await loadWorkbench(false);
      });
    });

    $("aiPlanEtfsContainer").querySelectorAll(".plan-add-watch-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await apiJson("/api/portfolio/item", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              code: btn.dataset.code,
              name: btn.dataset.name || null,
              held_shares: 0,
              sellable_shares: 0,
              avg_cost: 0,
              note: "AI波段主升备选观察",
            }),
          });
          showToast("buy", `已加入自选监控`, `${btn.dataset.code} ${btn.dataset.name || ""} 已加入桌面悬浮窗与自选盯盘列表。`);
          await loadPortfolio();
          await loadDailyPlan(false);
        } catch (err) {
          showToast("warn", "加入自选失败", String(err?.message || err));
        }
      });
    });
  }

  async function init() {
    syncAudioUi();
    bindEvents();
    await loadPortfolio();
    await loadTodayAlerts();
    await Promise.all([loadWorkbench(false), loadDailyPlan(false)]);
    recalcTTrade();
    setRefreshFreq(5000); // Default to 5s live refresh; user can switch to 2s / 15s / pause anytime
  }

  init().catch((err) => console.error("Init error:", err));
})();
