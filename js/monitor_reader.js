// 只读监测的数据入口。浏览器只保留最后一帧与本地选中项，不创建或推进演练世界。
window.createMonitorReader = function createMonitorReader() {
  let current = null;
  let chosen = null;
  let redraw;
  let lastProgress = 0;
  let stopped = false;
  let timer, watchdog, pending;
  let generation = 0;
  const byId = id => document.getElementById(id);

  // 将连接状态与模型风险分开显示，失联时保留最后一个有效时刻供核对。
  function status(text, stale = false) {
    const pill = byId("liveStatusPill");
    pill.textContent = text;
    pill.classList.toggle("is-paused", stale);
    pill.title = current ? "Python 模拟演练 · 最后有效帧 " + current.clock : "正在等待后端首帧";
  }

  // 只开放查看、选机、地图图层和局部缩放。隐藏旧版静态示例值，避免首次连接失败时误读。
  function configure() {
    document.querySelector(".brand-section").textContent = "三河站—大杨家坳段 · Python 模拟演练 · 只读";
    for (const control of document.querySelectorAll(
      ".nav-tab:not([data-page=monitor]), #btnPlayPause, .speed-btn, #topWindChip, #externalDrawer button, " +
      "#externalDrawer input, #externalDrawer select, #btnSendToSandbox, #manualTrain")) {
      control.disabled = true;
      control.title = "后端只读模式，操作功能请使用本地 index.html";
    }
    for (const selector of [".action-btn-row", "#verifyStepper", "#comparisonDetail", "#manualTrain",
      "#responseTierBadge", "#adviceSummaryBox", ".leg-prev", ".leg-coop"]) {
      const element = document.querySelector(selector);
      if (element) (element.closest(".leg-item") || element).hidden = true;
    }
    document.querySelector("#responseCard .tier-header-group strong").textContent = "风险判断";
    document.querySelector(".events-card summary").textContent = "演练事件记录";
    document.querySelector(".drawer-toggle strong").textContent = "后端模拟演练";
    byId("drawerChevron").textContent = "只读";
    byId("verifyStatusPill").textContent = "Python · 规则一版";
    byId("forecastDetail").open = true;
    document.querySelector(".trend-legend-inline").textContent = "当前预测 · 列车过段窗";
    document.querySelector('input[name="baseTileMode"][value="offline"]').checked = true;
    for (const id of ["clockDisplay", "topWindText", "navAirborneCount", "hudAirborneCount", "hudAlertCount",
      "hudPlanCount", "hudTrainText", "drawerSummaryText", "closeupTitle", "closeupRiskBadge",
      "sysRecommendTag", "userViewingTag", "trainTimes"]) byId(id).textContent = "—";
    for (const id of ["selectedTargetCard", "responseCard"]) byId(id).hidden = true;
    status("正在连接");
  }

  // 一帧中目标、航迹和预测必须同源同秒。缺帧时不允许拼接旧目标或换回 JS 计算。
  function accept(frame) {
    if (frame.source !== "python" || !frame.sessionId || !Number.isInteger(frame.worldSec) ||
        frame.worldSec !== frame.sourceSec || !Array.isArray(frame.targets) ||
        !Array.isArray(frame.trains) || !Array.isArray(frame.timetable) || !Array.isArray(frame.events)) {
      throw new Error("监测帧格式错误");
    }
    const sameSession = frame.sessionId === current?.sessionId;
    if (sameSession && frame.worldSec <= current.worldSec) return;
    for (const target of frame.targets) {
      const p = target.prediction;
      if (target.lastObservation?.sec !== frame.worldSec || p?.computedAtSec !== frame.worldSec ||
          p.obsSec !== frame.worldSec || p.secSamples?.length !== 61 || !target.risk?.reasons?.length) {
        throw new Error("观测和预测时刻不一致");
      }
    }
    if (!sameSession) chosen = null;
    const selected = frame.targets.find(t => t.id === chosen?.id && t.flightId === chosen.flightId);
    if (!selected) chosen = null;
    frame.selectedTargetId = selected?.id ?? frame.targets[0]?.id ?? null;
    frame.wind.bearingText = "吹向 " + frame.wind.bearing + "°";
    redraw(frame);
    current = frame;
    lastProgress = performance.now();
    status("后端只读");
  }

  // 串行查询避免响应乱序。服务不可用或同一秒长时间不变时停止更新显示，并自动尝试重连。
  async function poll() {
    if (stopped) return;
    const active = generation;
    const request = new AbortController();
    pending = request;
    const deadline = setTimeout(() => request.abort(), 4500);
    try {
      const reply = await fetch("/api/v1/monitor/snapshot", {cache:"no-store", signal:request.signal});
      if (!reply.ok) throw new Error("HTTP " + reply.status);
      const frame = await reply.json();
      if (!stopped && generation === active) accept(frame);
    } catch (error) {
      if (!stopped && generation === active) status(current ? "数据停止更新" : "后端未连接", true);
    } finally {
      clearTimeout(deadline);
      if (!stopped && generation === active) timer = setTimeout(poll, 500);
    }
  }

  // 页面恢复时重新订阅。第一帧由后端决定，切换标签页不会额外增加模拟秒。
  function connect() {
    stopped = false;
    watchdog = setInterval(() => {
      if (current && performance.now() - lastProgress > 3500) status("数据停止更新", true);
    }, 500);
    poll();
  }

  // 关闭页面时取消未完成的请求与定时器，防止历史页面继续轮询。
  function disconnect() {
    // 页面从浏览器缓存恢复后，上一轮尚未完成的请求不可覆盖新帧。
    generation++;
    stopped = true;
    clearTimeout(timer);
    clearInterval(watchdog);
    pending?.abort();
  }

  return {
    getViewFrame: () => current,
    // 同一帧内只改变用户选择，不重新向模型发送输入。
    selectTarget(id) {
      const t = current?.targets.find(t => t.id === id);
      if (!t) return;
      chosen = {id:t.id, flightId:t.flightId};
      current.selectedTargetId = id;
      redraw(current);
    },
    // 由现有页面提供唯一的渲染回调，所有面板共用一个快照。
    start(render) {
      redraw = render;
      configure();
      window.addEventListener("pagehide", disconnect);
      window.addEventListener("pageshow", event => { if (event.persisted) connect(); });
      connect();
    }
  };
};
