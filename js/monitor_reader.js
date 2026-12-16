// Python 演练的页面适配器。操作和时钟都交给后端，浏览器只选择目标、对照曲线与回看时刻。
window.createMonitorReader = function createMonitorReader() {
  const el = id => document.getElementById(id);
  const all = selector => [...document.querySelectorAll(selector)];
  const controls = "#externalDrawer button, #externalDrawer input, #externalDrawer select, .speed-btn, #topWindChip";
  let live, view, chosen, comparison, redraw, timer, watchdog, request, historyRequest;
  let stopped = false, offline = true, sending = false, generation = 0, progress = 0;
  const pending = [];
  const unavailable = () => offline || !live || !!view?.reviewMode;
  const selected = () => view?.targets.find(t => t.id === view.selectedTargetId);

  // 回看和断线时锁定控件。提交期间只锁定需要确认当前架次的按钮，其余输入按序处理。
  function lock() {
    const locked = unavailable();
    const t = selected(), actions = t?.response.actions || [];
    for (const node of all(controls)) node.disabled = locked;
    for (const node of all("[data-pilot-event]")) node.disabled = locked || sending || node.hidden;
    el("btnPlayPause").disabled = !view?.reviewMode && (locked || sending);
    el("btnToggleSignal").disabled = locked || sending || !t;
    el("btnSimPilotAck").disabled = locked || sending || !actions.includes("ack");
    el("btnSimPilotTurn").disabled = locked || sending || !actions.includes("divert");
    el("btnSimPilotTurn").textContent = t?.prediction.cooperative?.action==="turn" ? "模拟执行返航" : "模拟执行转离";
    for (const node of all("#pilotOptions button")) node.disabled = locked || sending;
    el("btnToggleSignal").textContent = t?.signalLost ? "恢复选中机信号" : "中断选中机信号";
  }

  // 网络状态、暂停和回看使用同一顶栏标记。暂停仍定期向后端确认连接。
  function status(text, stale=false) {
    offline = stale;
    const pill = el("liveStatusPill");
    pill.textContent = text || (view?.reviewMode ? "历史回看" : live?.paused ? "已暂停" : "后端运行");
    pill.classList.toggle("is-paused", stale || !!live?.paused);
    pill.classList.toggle("is-review", !!view?.reviewMode);
    pill.title = live ? "模拟演练 · 最后有效帧 " + live.clock : "等待 Python 首帧";
    lock();
  }

  // 保留原版布局，替换监测页操作入口，旧文件入口完全不调用此函数。
  function configure() {
    document.querySelector(".brand-section").title = "Python 后端 · 本地演练";
    for (const node of all(".nav-tab:not([data-page=monitor]), #btnSendToSandbox")) {
      node.disabled = true;
      node.title = "该工作区请使用本地 index.html";
    }
    document.querySelector("#responseCard .action-btn-row").hidden = true;
    el("chkAutoEscalate").closest("label").hidden = true;
    el("selectSpawnIntent").hidden = true;
    el("chkAutoPilotResp").checked = false;
    el("chkAutoPilotResp").nextElementSibling.textContent = "自动模拟回执和执行（默认手动）";
    el("pilotDelay").onchange = () => control("pilot",{enabled:true,pilotDelay:+el("pilotDelay").value});
    // 选择仅在本窗口高亮方案，只有点提醒或执行才发送对应的模拟事件。
    el("pilotOptions").onclick = e => {
      const item=e.target.closest("[data-route]");
      const t=selected();
      if (!item || !t || sending || unavailable()) return;
      chosen={id:t.id, flightId:t.flightId};
      comparison={action:item.dataset.route, flightId:t.flightId};
      show(view);
    };
    // 等服务端声明支持投放意图后才显示选项，旧进程不会收到不认识的字段。
    el("forecastDetail").open = false;
    el("pilotActions").onclick = e => {
      const action = e.target.closest("[data-pilot-event]")?.dataset.pilotEvent;
      if (action) respond(action);
    };
    el("cmPreviewList").onclick = e => {
      const action = e.target.closest("[data-compare]")?.dataset.compare;
      if (action && selected()) {
        comparison = {action, flightId:selected().flightId};
        el("forecastDetail").open = true;
        show(view);
      }
    };
    document.body.classList.add("python-monitor");
    document.querySelector('input[name="baseTileMode"][value="online"]').checked = true;
    for (const id of ["clockDisplay","topWindText","navAirborneCount","hudAirborneCount","hudAlertCount",
       "hudPlanCount","hudTrainText","drawerSummaryText","closeupTitle","closeupRiskBadge",
       "sysRecommendTag","userViewingTag","trainTimes"]) el(id).textContent = "—";
    for (const id of ["selectedTargetCard","responseCard"]) el(id).hidden = true;
    status("正在连接",true);
  }

  // 一次性切换同秒的地图、局部窗、右侧队列与曲线，不把手选对照方案写回服务器。
  function show(frame) {
    view = frame;
    const active = frame.targets.find(t => t.id === chosen?.id && t.flightId === chosen.flightId);
    const t = active || frame.targets[0];
    if (!active && !frame.reviewMode) chosen = null;
    frame.selectedTargetId = t?.id || null;
    frame.wind.bearingText = window.PhysicsEngine.formatBearingText(frame.wind.bearing);
    if (t) {
      const r = t.response;
      const key = !frame.reviewMode && comparison?.flightId === t.flightId
        ? comparison.action : r.contact?.requestedRoute || r.comparison;
      t.prediction.cooperative = r.alternatives.find(a => a.action === key) || r.alternatives[0];
    }
    redraw(frame);
    lock();
  }

  // 根据服务端时间同步控件，其他浏览器改动暂停、倍速和自动回执时本页也会更新。
  function syncControls(frame) {
    el("btnPlayPause").textContent = frame.reviewMode ? "返回实时" : frame.paused ? "继续" : "暂停";
    for (const b of all(".speed-btn")) b.classList.toggle("is-active", +b.dataset.speed === frame.speedMultiplier);
    el("chkAutoPilotResp").checked = frame.autoPilotResponse;
    el("pilotDelayBox").hidden = !frame.autoPilotResponse || frame.monitorVersion<3;
    if (frame.pilotDelay) el("pilotDelay").value = String(frame.pilotDelay);
    el("selectSpawnIntent").hidden = !frame.monitorVersion;
    el("autoArrivals").parentElement.lastChild.textContent = frame.monitorVersion
      ? " 临时旅拍机 · 每 45 秒抽取空闲地块" : " 临时旅拍机 · 每 45 秒模拟进场";
    el("hudPlanCount").title = (frame.plans || []).map(p=>p.fieldCode+" · "+p.status).join("\n");
    el("manualTrain").hidden = !selected() || selected().risk.rank > 1;
  }

  // 接收同秒的新版本，拒绝过期帧。断联目标使用最后观测秒，预测来源仍为当前秒。
  function accept(frame) {
    if (frame.source !== "python" || !frame.sessionId || !Number.isInteger(frame.revision) ||
        frame.sourceSec !== frame.worldSec) throw new Error("版本不匹配");
    for (const t of frame.targets) {
      const p = t.prediction;
      if ((!t.signalLost && t.lastObservation.sec !== frame.worldSec) || p.obsSec !== t.lastObservation.sec ||
          p.computedAtSec !== frame.worldSec || p.secSamples.length !== 61 || !t.response?.alternatives) {
        throw new Error("版本不匹配");
      }
    }
    const same = frame.sessionId === live?.sessionId;
    if (same && (frame.worldSec < live.worldSec ||
        (frame.worldSec === live.worldSec && frame.revision <= live.revision))) {
      if (frame.paused) progress = performance.now();
      if (performance.now() - progress < 4000) status();
      return;
    }
    if (!same) {
      comparison = chosen = null;
      historyRequest?.abort();
    }
    // 与原版一致，打开场景先选 B，手动投放后跟随新目标，自动进场不抢走用户选择。
    const focus = frame.spawnedId || (!same && "B");
    const pick = focus && frame.targets.find(t=>t.id===focus);
    if (pick) chosen={id:pick.id,flightId:pick.flightId};
    live = frame;
    progress = performance.now();
    if (!same || !view?.reviewMode) show(frame);
    else el("reviewClockText").textContent = "回看 " + view.clock + " ｜ 现场 " + live.clock;
    status();
  }

  // 右栏先展示同一架飞机的两个假设。用数值标出仍会进入的范围，不因距离略有改善就标为成功。
  function pilotChoice(t) {
    const r=t.response, d=t.disposition, alt=t.prediction.cooperative;
    const offered=r.actions.includes("notice");
    el("pilotChoice").hidden = view.reviewMode || !alt || view.monitorVersion<3;
    if (!alt) return;
    const automatic=!!r.due || (offered && view.autoPilotResponse);
    el("pilotMode").textContent = automatic ? "自动响应 · 演练" : "手动响应 · 演练";
    el("pilotHint").textContent = offered ? "假设 "+alt.delay+" 秒后执行" :
      r.due ? "倒计时按演练时钟计算" : d.ackSec==null ? "等待回执 · 尚未执行" : "选择方案后手动执行";
    for (const button of all("#pilotOptions [data-route]")) {
      const row = r.alternatives.find(a=>a.action===button.dataset.route);
      button.hidden=!row;
      if (!row) continue;
      button.setAttribute("aria-pressed",String(row.action===alt.action));
      const note=document.createElement("small");
      note.className=row.ttc100!=null?"is-risk":"";
      const result=row.ttc30===0 ? "已在核心区" : row.ttc30!=null ? "预计进核心区" : row.ttc100===0 ? "已在近轨带" :
        row.ttc100!=null ? "预计入带" : "未预计入带";
      note.textContent="最近 "+row.minDist.toFixed(1)+" m · "+result;
      button.replaceChildren(row.label,note);
    }
    const notice=document.querySelector('[data-pilot-event="notice"]');
    notice.textContent="模拟提醒 · "+alt.label;
    for (const action of ["turn","divert"]) {
      const button=document.querySelector('[data-pilot-event="'+action+'"]');
      if (action!==alt.action && view.monitorVersion>=3) button.hidden=true;
    }
  }

  // 原有响应建议、分级标签、已发生的步骤和两条试算曲线共用当前选中架次。
  function renderResponse(target) {
    const r = target.response, d = target.disposition, p = target.prediction;
    const tier = el("responseTierBadge");
    tier.textContent = r.tier ? "响应 " + r.tier + " 级" : "常态跟踪";
    tier.className = "tier-badge tier-" + r.tier;
    el("verifyStatusPill").textContent = r.status;
    el("verifyStatusPill").title = "当前风险与响应级别分别计算，试算不改变飞机位置";
    const waiting = r.due ? "自动模拟"+(r.due.route==="turn"?"返航":"转离")+"还剩 "+
      Math.max(0,r.due.turn-view.worldSec)+" 秒。" : "";
    const displayed = p.cooperative;
    const comparisonText = displayed && r.alternatives.every(a=>a.ttc30!=null) ? "两种试算均涉及核心区，仍需人工复核。" : displayed && displayed.action !== r.comparison
      ? "当前对照"+displayed.label+"，最近距轨 "+p.minDist+" → "+displayed.minDist+" m。"+
        (displayed.ttc30!=null?"仍涉及核心区。":displayed.ttc100==null?"未预计入带。":"仍涉及近轨带。")
      : r.explanation;
    el("adviceSummaryBox").textContent = [r.advice,waiting,comparisonText,r.reportText].filter(Boolean).join(" ");
    el("pilotActions").hidden = !r.actions.length || view.reviewMode;
    for (const button of all("[data-pilot-event]")) button.hidden = !r.actions.includes(button.dataset.pilotEvent);
    pilotChoice(target);
    el("verifyStepper").hidden = !(r.contactable ?? target.registered) || d.stage === "idle" || target.signalLost;
    const count = d.recedingStreak || 0;
    const steps = [["提醒",d.noticeSec!=null],[r.status==="未回应"?"未回应":"回执",d.ackSec!=null],
      [d.turnStartSec==null?"执行":r.route==="turn"?"返航指令":"转离指令",d.turnStartSec!=null],
      [d.clearedSec!=null?"已解除":"复核 "+count+"/3",d.clearedSec!=null]];
    el("verifyStepper").querySelectorAll(".v-step").forEach((node,i)=>{
      node.textContent = steps[i][0];
      node.classList.toggle("is-done",steps[i][1]);
      node.classList.toggle("is-active",d.clearedSec==null && i===steps.findIndex(s=>!s[1]));
    });
    el("activeJob").textContent = [target.lastObservation.jobLabel,
      target.signalLost ? "最后观测 · "+(view.worldSec-target.lastObservation.sec)+" 秒前" :
      d.noticeSec!=null && d.stage!=="idle" && (d.ackSec==null?"未回执":"已回执")].filter(Boolean).join(" · ");
    const alt = p.cooperative;
    const legend = document.querySelector(".trend-legend-inline");
    legend.replaceChildren();
    for (const [cls,label] of [["dot-cyan","当前预测"],["dot-green",alt?.label],["dot-train","列车过段窗"]]) {
      if (!label) continue;
      const dot = document.createElement("i");
      dot.className = cls;
      if (cls==="dot-cyan" && target.risk.rank>=3) dot.style.background = target.risk.rank===4 ? "#ff5a67" : "#ff9f43";
      legend.append(dot,label);
    }
    const key = document.querySelector(".leg-coop").parentElement;
    key.hidden = !alt;
    key.lastChild.textContent = alt?.label || "";
    const old = document.querySelector(".leg-prev").parentElement;
    old.hidden = !target.previousPrediction;
    if (target.previousPrediction) old.lastChild.textContent = "变更前 · "+(view.worldSec-target.previousPrediction.computedAtSec)+" 秒前";
    // 未登记目标不假设飞手会回执，改为展示后端计算的两种模拟通报结果。
    const preview = r.railPreview;
    el("comparisonDetail").hidden = !alt && !preview;
    const report = document.querySelector('[data-pilot-event="report"]');
    report.className="btn-chip";
    report.style.order="";
    const list = el("cmPreviewList");
    const lines = r.alternatives.map(item => {
      const button = document.createElement("button");
      button.type="button";
      button.className="btn-chip"+(item===alt?" is-active":"");
      button.dataset.compare=item.action;
      const when = item.ttc100 == null ? "未入带" : item.ttc100===0 ? "已入带" : item.ttc100+" s 入带";
      button.textContent = item.label+" · "+item.delay+" s 后响应 · 最近 "+item.minDist+" m · "+when+(item.trainConflict?" · 列车交叠":"");
      return button;
    });
    if (preview) {
      const text = document.createElement("div");
      text.className = "metric-sub";
      text.textContent = "仅记录通报不改变车次。模拟调整" +
        (preview.length ? "预计影响 " + preview.join("、") + "。" : "预计无班次变化。");
      lines.push(text);
    }
    // 保留按钮节点，防止滚动更新时鼠标按下与松开落在两个不同元素上。
    if (list.innerHTML !== lines.map(node=>node.outerHTML).join("")) list.replaceChildren(...lines);
  }

  // 串行轮询，命令发送前取消旧查询，不自动重发可能已被服务端接收的操作。
  async function exchange(path="snapshot", body=null) {
    if (stopped) return;
    const id = ++generation;
    clearTimeout(timer);
    request?.abort();
    request = new AbortController();
    const controller = request;
    const deadline = setTimeout(()=>controller.abort(),8000);
    sending = !!body;
    lock();
    try {
      const opts = {cache:"no-store", signal:controller.signal};
      if (body) Object.assign(opts,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
      const reply = await fetch("/api/v1/monitor/"+path,opts);
      const frame = await reply.json();
      if (stopped || id!==generation) return;
      if (!reply.ok) {
        pending.length=0;
        if (!body) throw new Error("读取失败");
        message(typeof frame.detail==="string" ? frame.detail : "操作未提交，请核对当前状态");
        if (live) show(live);
        return;
      }
      accept(frame);
    } catch(error) {
      if (stopped || id!==generation) return;
      pending.length=0;
      status(error.message==="版本不匹配" ? "请重启后端" : live ? "数据停止更新" : "后端未连接",true);
      if (body) message("操作结果未确认，请核对演练事件记录。");
    } finally {
      clearTimeout(deadline);
      if (!stopped && id===generation) {
        sending = false;
        lock();
        const next = pending.shift();
        if (next && next.session === live?.sessionId && !unavailable()) send("control", next.fields);
        else {
          pending.length=0;
          timer = setTimeout(()=>exchange(),body?0:300);
        }
      }
    }
  }

  // 页面只写明本次动作。目标位置、轨迹、判断与时刻均由服务端复核。
  function message(text) {
    el("pilotMessage").hidden = !text;
    el("pilotMessage").textContent = text;
  }

  // 共用会话和版本，冲突时不自动重发。
  function send(path, fields) {
    if (unavailable()) return;
    // 不重放回执或通报，也不把前一演练中的点击带到新场景。连续调节同一输入取最后值。
    if (sending) {
      if (path!=="control") return;
      const last = pending.at(-1);
      if (last?.fields.action === fields.action && ["weather","wind","speed","arrivals","pilot"].includes(fields.action)) {
        last.fields=fields;
      } else if (pending.length < 12) pending.push({session:live.sessionId,fields});
      else message("操作较多，请等待当前输入完成。");
      return;
    }
    message("");
    const {sessionId,revision,sourceSec} = live;
    return exchange(path,{sessionId,revision,sourceSec,...fields});
  }

  // 锁定所选架次，避免重排后误操作另一架。
  function respond(action) {
    const t = selected();
    if (!t || sending || unavailable() || (action!=="signal" && !t.response.actions.includes(action))) return;
    chosen = {id:t.id,flightId:t.flightId};
    const route=action==="notice" && view.monitorVersion>=3 ? t.prediction.cooperative?.action : undefined;
    send("response",{action,...chosen,route});
  }

  // 风场和班次作用于整个模拟世界。
  function control(action, fields={}) {
    return send("control",{action,...fields});
  }

  // 回看使用单独请求，拖动滑条只显示最后选定的时刻，后台时间仍按原设置推进。
  async function seekHistorySnapshot(second, targetId) {
    if (!live || sending || offline) return;
    historyRequest?.abort();
    const controller = historyRequest = new AbortController();
    const session = live.sessionId;
    try {
      const res = await fetch("/api/v1/monitor/history?session="+session+"&second="+Math.ceil(second),
                              {signal:controller.signal,cache:"no-store"});
      const frame = await res.json();
      if (controller.signal.aborted || live.sessionId!==session) return;
      if (!res.ok) return message("时刻超出本轮保留范围。");
      const t = frame.targets.find(t=>t.id===(targetId||view.selectedTargetId));
      if (t) chosen={id:t.id,flightId:t.flightId};
      show(frame);
      status();
    } catch(e) {
      if (!controller.signal.aborted) message("无法读取该秒历史记录。");
    }
  }

  // 取消未返回的历史请求并恢复最新帧。
  function exitReviewToLive() {
    historyRequest?.abort();
    if (live) show(live);
    status(offline ? "数据停止更新" : "",offline);
  }

  // 在恢复页面时重新启动更新检测。
  function connect() {
    stopped=false;
    watchdog=setInterval(()=>{
      if (live && performance.now()-progress>5000) status("数据停止更新",true);
    },500);
    exchange();
  }

  // 页面隐藏时释放请求和定时器。
  function disconnect() {
    stopped=true;
    pending.length=0;
    generation++;
    clearTimeout(timer);
    clearInterval(watchdog);
    request?.abort();
    historyRequest?.abort();
  }

  // 适配原页面的控制器接口，避免启动本地 JS 世界或向外部系统发送指令。
  return {
    getViewFrame:()=>view, renderResponse, syncControls, unavailable,
    seekHistorySnapshot, exitReviewToLive,
    togglePaused:()=>view?.reviewMode ? exitReviewToLive() : control("pause",{enabled:!live.paused}),
    setSpeedMultiplier:multiplier=>control("speed",{multiplier}),
    setAutomation:(name,enabled)=>control(name==="autoWeather"?"weather":"arrivals",{enabled}),
    setAutoPilotResponse:enabled=>control("pilot",{enabled,...(enabled && live?.monitorVersion>=3 ? {pilotDelay:+el("pilotDelay").value} : {})}),
    setWind:({speed,bearing})=>control("wind",{speed,bearing}),
    loadScenario:scene=>control("scene",{scene}),
    spawnExternalTarget:({coord,category,intent})=>control("spawn",{coord,category,...(live?.monitorVersion?{intent}:{})}),
    dispatchTrainNow:()=>control("dispatch"),
    delayNextTrain:()=>control("delay"),
    notifyRailDuty:()=>control("restrict"),
    toggleTargetSignal:()=>respond("signal"),
    triggerPilotAck:()=>respond("ack"),
    triggerPilotTurnAway:()=>respond(selected()?.prediction.cooperative?.action || "divert"),
    selectTarget(id) {
      const t = view?.targets.find(t=>t.id===id);
      if (!t) return;
      chosen={id:t.id,flightId:t.flightId};
      comparison=null;
      message("");
      show(view);
    },
    start(render) {
      redraw=render;
      configure();
      window.addEventListener("pagehide",disconnect);
      window.addEventListener("pageshow",e=>{if(e.persisted)connect();});
      connect();
    }
  };
};
