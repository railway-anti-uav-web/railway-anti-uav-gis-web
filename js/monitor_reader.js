// Python 演练的页面适配器。操作和时钟都交给后端，浏览器只选择目标、对照曲线与回看时刻。
window.createMonitorReader = function createMonitorReader() {
  const el = id => document.getElementById(id);
  const all = selector => [...document.querySelectorAll(selector)];
  // 抽屉折叠开关 (#btnToggleDrawer) 与顶栏风场徽章 (#topWindChip) 始终允许展开/收起，仅在回看或断线时禁用内部操作控件
  const controls = "#drawerBody button, #drawerBody input, #drawerBody select, .drawer-quick-actions button, .speed-btn";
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
    const pilotAct = ["turn","divert"].includes(t?.prediction.cooperative?.action)
      ? t.prediction.cooperative.action : (t?.response.contact?.requestedRoute || t?.response.comparison || "divert");
    el("btnSimPilotTurn").textContent = pilotAct==="turn" ? "模拟执行返航" : "模拟执行转离";
    for (const node of all("#pilotOptions button, #btnExecRecCm, #deviceCmList [data-exec-cm], #cmPreviewList [data-exec-cm]")) node.disabled = locked || sending;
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

  // 保留原版布局，替换监测页操作入口；第 5.2 阶段已解锁「推演沙盘」与「转入沙盘」，仅「作业计划」待第 5.3 阶段接入。
  function configure() {
    document.querySelector(".brand-section").title = "Python 后端 · 本地演练";
    for (const node of all(".nav-tab[data-page=plans]")) {
      node.disabled = true;
      node.title = "作业计划页待第 5.3 阶段接入，临时查看请使用本地 index.html";
    }
    document.querySelector("#responseCard .action-btn-row").hidden = true;
    el("chkAutoEscalate").checked = false;
    el("chkAutoEscalate").nextElementSibling.textContent = "低级手段未见效时自动逐级升级（默认手动）";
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
    const onPickCompare = e => {
      if (e.target.closest("[data-exec-cm]")) return;
      const action = e.target.closest("[data-compare]")?.dataset.compare;
      if (action && selected()) {
        comparison = {action, flightId:selected().flightId};
        el("forecastDetail").open = true;
        show(view);
      }
    };
    el("cmPreviewList").onclick = onPickCompare;
    el("deviceCmList").onclick = onPickCompare;
    document.body.classList.add("python-monitor");
    document.querySelector('input[name="baseTileMode"][value="online"]').checked = true;
    for (const id of ["clockDisplay","topWindText","navAirborneCount","hudAirborneCount","hudAlertCount",
       "hudPlanCount","hudTrainText","drawerSummaryText","closeupTitle","closeupRiskBadge",
       "sysRecommendTag","userViewingTag","trainTimes"]) el(id).textContent = "—";
    for (const id of ["selectedTargetCard","responseCard"]) el(id).hidden = true;
    status("正在连接",true);
  }

  // 将后端设备手段预演条目包装成与飞手响应一致的绿色对照曲线结构，供大地图、近景窗与 60s 曲线共用。
  function asCoopCurve(m) {
    if (!m || !m.pathLL) return null;
    return {
      action: m.key, label: m.tierTag + "·" + m.name, pathLL: m.pathLL,
      secSamples: m.secSamples || [], minDist: m.minDist, ttc100: m.ttc100,
      ttc30: m.ttc30, delay: m.delaySec, trainConflict: m.trainConflict
    };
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
      const r = t.response, cms = t.countermeasures || [];
      const key = !frame.reviewMode && comparison?.flightId === t.flightId
        ? comparison.action : r.contact?.requestedRoute || r.comparison;
      const fromPilot = r.alternatives.find(a => a.action === key);
      const fromCm = cms.find(m => m.key === key && m.pathLL);
      const recCm = cms.find(m => m.recommended && m.pathLL) || cms.find(m => m.available && m.pathLL);
      t.prediction.cooperative = fromPilot || asCoopCurve(fromCm) || r.alternatives[0] || asCoopCurve(recCm) || undefined;
    }
    redraw(frame);
    lock();
  }

  // 根据服务端时间同步控件，其他浏览器改动暂停、倍速、自动回执和自动升级时本页也会更新。
  function syncControls(frame) {
    el("btnPlayPause").textContent = frame.reviewMode ? "返回实时" : frame.paused ? "继续" : "暂停";
    for (const b of all(".speed-btn")) b.classList.toggle("is-active", +b.dataset.speed === frame.speedMultiplier);
    el("chkAutoPilotResp").checked = frame.autoPilotResponse;
    if ("autoEscalate" in frame) el("chkAutoEscalate").checked = !!frame.autoEscalate;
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

  // 右栏先展示同一架飞机的两个飞手假设。进入设备驱离后隐藏飞手路线选择器。
  function pilotChoice(t) {
    const r=t.response, d=t.disposition, cur=t.prediction.cooperative;
    const alt=r.alternatives.find(a=>a.action===cur?.action) ||
      r.alternatives.find(a=>a.action===(r.contact?.requestedRoute || r.comparison)) || r.alternatives[0];
    const offered=r.actions.includes("notice");
    el("pilotChoice").hidden = view.reviewMode || !alt || Boolean(d.activeMethodKey) || view.monitorVersion<3;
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
    const comparisonText = displayed && r.alternatives.length > 0 && r.alternatives.every(a=>a.ttc30!=null)
      ? "两种试算均涉及核心区，仍需人工复核。"
      : displayed && displayed.action !== r.comparison
      ? "当前对照"+displayed.label+"，最近距轨 "+p.minDist+" → "+displayed.minDist+" m。"+
        (displayed.ttc30!=null?"仍涉及核心区。":displayed.ttc100==null?"未预计入带。":"仍涉及近轨带。")
      : r.explanation;
    el("adviceSummaryBox").textContent = [r.advice,waiting,comparisonText,r.reportText].filter(Boolean).join(" ");
    el("pilotActions").hidden = !r.actions.length || view.reviewMode;
    for (const button of all("[data-pilot-event]")) button.hidden = !r.actions.includes(button.dataset.pilotEvent);
    pilotChoice(target);
    const hasDevice = Boolean(d.activeMethodKey);
    el("verifyStepper").hidden = (!hasDevice && (!(r.contactable ?? target.registered) || d.stage === "idle")) || target.signalLost;
    const count = d.recedingStreak || 0;
    const steps = hasDevice
      ? [["1. 手段下发", d.noticeSec!=null],
         ["2. 波束锁定", d.ackSec!=null],
         [d.landedSec!=null ? "3. 受控触地" : target.lastObservation.mode==="controlled_descending" ? "3. 受控缓降中" : "3. 波束偏离",
          d.landedSec!=null || count>0 || target.lastObservation.mode==="controlled_descending"],
         [d.clearedSec!=null ? "4. 停波解除" : "4. 复核 "+count+"/3", d.clearedSec!=null]]
      : [["提醒",d.noticeSec!=null],[r.status==="未回应"?"未回应":"回执",d.ackSec!=null],
         [d.turnStartSec==null?"执行":r.route==="turn"?"返航指令":"转离指令",d.turnStartSec!=null],
         [d.clearedSec!=null?"已解除":"复核 "+count+"/3",d.clearedSec!=null]];
    el("verifyStepper").querySelectorAll(".v-step").forEach((node,i)=>{
      node.textContent = steps[i][0];
      node.classList.toggle("is-done",steps[i][1]);
      node.classList.toggle("is-active",d.clearedSec==null && i===steps.findIndex(s=>!s[1]));
    });
    const beamText = target.activeBeam ? `${target.activeBeam.stationName}波束 ${target.activeBeam.powerPct}%` : "";
    el("activeJob").textContent = [target.lastObservation.jobLabel, beamText,
      target.signalLost ? "最后观测 · "+(view.worldSec-target.lastObservation.sec)+" 秒前" :
      !hasDevice && d.noticeSec!=null && d.stage!=="idle" && (d.ackSec==null?"未回执":"已回执")].filter(Boolean).join(" · ");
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
    if (target.previousPrediction) {
      const tag = target.previousPrediction.lockedForAction ? "执行前原预测" : "变更前";
      old.lastChild.textContent = tag+" · "+(view.worldSec-target.previousPrediction.computedAtSec)+" 秒前";
    }
    // 首屏直出《一至三级柔性驱离手段》列表与顶部系统推荐横幅（无需展开折叠项即可看懂推荐依据、预览 60s 轨迹和一键执行）。
    const deviceBox = el("deviceCmBox");
    const deviceList = el("deviceCmList");
    const recBanner = el("deviceCmRecBanner");
    const cms = target.countermeasures || [];
    if (view.monitorVersion < 4) {
      deviceBox.hidden = false;
      recBanner.hidden = true;
      deviceList.innerHTML = `<div class="muted-hint" style="color:#f5c84c;padding:6px;">当前连接的 Python 后端仍是旧进程（版本 v${view.monitorVersion||1}），请关闭旧窗口并重新双击「启动模型后端.bat」后刷新页面。</div>`;
    } else {
      deviceBox.hidden = target.signalLost || !cms.length;
      const recItem = cms.find(m => m.recommended && m.available);
      const canExecRec = recItem && !view.reviewMode && d.landedSec == null &&
        !(d.activeMethodKey === recItem.key && d.clearedSec == null) &&
        (recItem.key !== "sms_voice" || r.actions.includes("notice"));
      recBanner.hidden = !canExecRec;
      if (canExecRec) {
        el("deviceCmRecReason").textContent = "系统推荐：" + (recItem.recommendReason || `优先采用${recItem.tierTag}·${recItem.name}`);
        const recBtn = el("btnExecRecCm");
        recBtn.dataset.execCm = recItem.key;
        recBtn.textContent = `★ 执行${recItem.tierTag}·${recItem.name}`;
      }
      const cmNodes = cms.map(m => {
        const row = document.createElement("div");
        const isAct = d.activeMethodKey === m.key && d.clearedSec == null;
        const isPrev = alt?.action === m.key;
        row.className = `cm-row ${m.recommended ? "is-recommended" : ""} ${isAct ? "is-active-cm" : ""} ${isPrev ? "is-previewing" : ""}`.trim();
        if (m.available && m.pathLL) row.dataset.compare = m.key;
        const tag = document.createElement("span");
        tag.className = "cm-tier-tag";
        tag.textContent = m.tierTag;
        const main = document.createElement("div");
        main.className = "cm-main-col";
        const nm = document.createElement("span");
        nm.className = "cm-name";
        nm.textContent = m.name + (m.stationName ? `（${m.stationName} ${Math.round(m.stationDist)}m）` : "");
        const sm = document.createElement("span");
        sm.className = "cm-summary";
        sm.textContent = m.summaryText;
        main.append(nm, sm);
        const ctrlWrap = document.createElement("div");
        if (view.reviewMode) {
          const sp = document.createElement("span");
          sp.className = "cm-unavail";
          sp.textContent = m.recommended ? "★推荐" : m.feasible ? "可行" : "受限";
          ctrlWrap.append(sp);
        } else if (isAct) {
          const sp = document.createElement("span");
          sp.className = "cm-unavail";
          sp.style.color = "#69d8ff";
          sp.textContent = d.landedSec != null ? "已降落" : "波束中";
          ctrlWrap.append(sp);
        } else if (m.available && m.key === "sms_voice" && r.actions.includes("notice") && d.landedSec == null) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "cm-act-btn" + (m.recommended ? " is-rec" : "");
          btn.dataset.execCm = "sms_voice";
          btn.textContent = m.recommended ? "★ 劝离" : "劝离";
          ctrlWrap.append(btn);
        } else if (m.available && m.key !== "sms_voice" && d.landedSec == null) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "cm-act-btn" + (m.recommended ? " is-rec" : "");
          btn.dataset.execCm = m.key;
          btn.textContent = m.recommended ? "★ 推荐" : m.feasible ? "执行" : "试执行";
          ctrlWrap.append(btn);
        } else {
          const sp = document.createElement("span");
          sp.className = "cm-unavail";
          sp.textContent = m.available ? "已提醒" : "受限";
          ctrlWrap.append(sp);
        }
        row.append(tag, main, ctrlWrap);
        return row;
      });
      if (deviceList.innerHTML !== cmNodes.map(n => n.outerHTML).join("")) deviceList.replaceChildren(...cmNodes);
    }

    const preview = r.railPreview;
    el("comparisonDetail").hidden = !r.alternatives.length && !preview;
    el("comparisonDetail").querySelector("summary").textContent = "查看备选方案";
    const report = document.querySelector('[data-pilot-event="report"]');
    report.className="btn-chip";
    report.style.order="";
    const list = el("cmPreviewList");
    const lines = r.alternatives.map(item => {
      const button = document.createElement("button");
      button.type="button";
      button.className="btn-chip"+(alt?.action===item.action?" is-active":"");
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
      if (last?.fields.action === fields.action && ["weather","wind","speed","arrivals","pilot","escalate"].includes(fields.action)) {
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
    const pilotAct = ["turn","divert"].includes(t.prediction.cooperative?.action)
      ? t.prediction.cooperative.action : (t.response.contact?.requestedRoute || t.response.comparison);
    const route=action==="notice" && view.monitorVersion>=3 ? pilotAct : undefined;
    send("response",{action,...chosen,route});
  }

  // 下发一至三级设备柔性驱离手段（短信劝离复用提醒事件）。
  function executeCountermeasure(_targetId, methodKey) {
    const t = selected();
    if (!t || sending || unavailable()) return;
    if (methodKey === "sms_voice") return respond("notice");
    chosen = {id:t.id,flightId:t.flightId};
    send("response",{action:"countermeasure",method:methodKey,...chosen});
  }

  // 风场和班次作用于整个模拟世界。
  function control(action, fields={}) {
    return send("control",{action,...fields});
  }

  // 回看使用单独请求，传入 revision 时精准还原暂停同秒的某一步操作快照；拖动滑条按整秒浏览。
  async function seekHistorySnapshot(second, targetId, revision) {
    if (!live || sending || offline) return;
    historyRequest?.abort();
    const controller = historyRequest = new AbortController();
    const session = live.sessionId;
    const revQuery = Number.isInteger(revision) ? "&revision="+revision : "";
    try {
      const res = await fetch("/api/v1/monitor/history?session="+session+"&second="+Math.ceil(second)+revQuery,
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
    refreshNow:()=>exchange(),
    seekHistorySnapshot, exitReviewToLive,
    togglePaused:()=>view?.reviewMode ? exitReviewToLive() : control("pause",{enabled:!live.paused}),
    setSpeedMultiplier:multiplier=>control("speed",{multiplier}),
    setAutomation:(name,enabled)=>control(name==="autoWeather"?"weather":"arrivals",{enabled}),
    setAutoPilotResponse:enabled=>control("pilot",{enabled,...(enabled && live?.monitorVersion>=3 ? {pilotDelay:+el("pilotDelay").value} : {})}),
    setAutoEscalate:enabled=>control("escalate",{enabled}),
    executeCountermeasure,
    setWind:({speed,bearing})=>control("wind",{speed,bearing}),
    loadScenario:scene=>control("scene",{scene}),
    spawnExternalTarget:({coord,category,intent})=>control("spawn",{coord,category,...(live?.monitorVersion?{intent}:{})}),
    dispatchTrainNow:()=>control("dispatch"),
    delayNextTrain:()=>control("delay"),
    notifyRailDuty:()=>control("restrict"),
    toggleTargetSignal:()=>respond("signal"),
    triggerPilotAck:()=>respond("ack"),
    triggerPilotTurnAway:()=>{
      const t=selected();
      const act=["turn","divert"].includes(t?.prediction.cooperative?.action)
        ? t.prediction.cooperative.action : (t?.response.contact?.requestedRoute || t?.response.comparison || "divert");
      return respond(act);
    },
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
