// 第 5.2 阶段「推演沙盘」Python 后端适配器（含 NDJSON 实时流式计算过程可视化与 20 次逐条样本明细）：
// 1. 保留快照原始浮点精度（未改动滑块不覆盖原值，修复 P01），滑块不再显示冗余“已改”胶囊；
// 2. 拖动滑块时 20ms 快速预览双线，松开滑块或点击「开始推演」立即启动流式实算，绝不锁死推演按钮；
// 3. 实时流式展示“20 次扰动积分 → 5 项单因素归因 → 9 项驱离方案评估”每一步过程，地图逐条画出轨迹，支持点击任意一次样本高亮核验。
window.createSandboxReader = function createSandboxReader(hooks = {}) {
  const el = id => document.getElementById(id);
  const candidateFields = window.CANDIDATE_FIELDS || [];
  const physics = window.PhysicsEngine;

  let entryMode = "flight";       // "flight" | "field"
  let rightFieldView = "profile"; // 候选田块模式下右栏子视图："profile" | "sim"
  let baseline = null;            // 服务端返回的完整精度快照元数据
  let initialBaselineSummary = null; // 未改参初始快照的首轮 20 次结论摘要，供调参后定量对比变化量
  let analysis = null;            // 最近一次完整或快速推演结果
  let fieldProfile = null;        // 最近一次候选田块网格画像
  let selectedMethod = null;      // 当前选中的处置方案 key
  let highlightRunIdx = null;     // 用户在 20 次明细表点击高亮的单次样本序号 (0..19)
  let liveStreamPaths = [];       // 流式计算期间已算完的扰动轨迹列表
  let liveStreamRuns = [];        // 流式计算期间已算完的样本行
  let timelineSec = 0;            // 地图与 60s 曲线共享的时间轴当前秒数 (0..60)
  let timelineTimer = null;       // 60s 推演动画播放定时器

  let quickTimer = null;
  let autoFullTimer = null;
  let quickSeq = 0;
  let streamSeq = 0;
  let streamController = null;

  // 记录用户主动拖动过的滑块键名；未拖动过的键绝不传给后端 overrides，保留原始小数精度（P01）
  const touched = new Set();

  const SLIDER_META = [
    { id: "sbWindSpeed", valId: "sbWindSpeedVal", key: "windSpeed", label: "风速", unit: "m/s", digits: 1 },
    { id: "sbWindBearing", valId: "sbWindBearingVal", key: "windBearing", label: "风向", unit: "°", digits: 0 },
    { id: "sbBattery", valId: "sbBatteryVal", key: "battery", label: "电量", unit: "%", digits: 1 },
    { id: "sbPayload", valId: "sbPayloadVal", key: "payload", label: "载荷", unit: "kg", digits: 1 },
    { id: "sbDelaySec", valId: "sbDelaySecVal", key: "pilotDelaySec", label: "时延", unit: "s", digits: 1 },
    { id: "sbTrainShift", valId: "sbTrainShiftVal", key: "trainShiftSec", label: "列车", unit: "s", digits: 0 }
  ];

  function stopTimeline() {
    if (timelineTimer) {
      clearInterval(timelineTimer);
      timelineTimer = null;
    }
    const btn = el("btnSbPlayTimeline");
    if (btn) btn.textContent = "▶ 播放";
  }

  function toggleTimeline() {
    if (!analysis) return;
    if (timelineTimer) {
      stopTimeline();
      return;
    }
    if (timelineSec >= 60) timelineSec = 0;
    const btn = el("btnSbPlayTimeline");
    if (btn) btn.textContent = "⏸ 暂停";
    timelineTimer = setInterval(() => {
      timelineSec += 1;
      if (timelineSec >= 60) {
        timelineSec = 60;
        stopTimeline();
      }
      renderCenterStage();
    }, 115);
  }

  function riskTone(levelKey) {
    return `tone-${levelKey || "normal"}`;
  }

  function setStatus(text) {
    const tag = el("sbStatusTag");
    if (tag) tag.textContent = text || "按方案参数估算";
    const runBtn = el("btnRunSandboxFull");
    if (runBtn) runBtn.disabled = !baseline;
  }

  function setProgress(visible, stageText = "", pct = 0, subText = "") {
    const box = el("sbProgressBox");
    if (!box) return;
    box.hidden = !visible;
    if (!visible) return;
    el("sbProgressStage").textContent = stageText;
    el("sbProgressPct").textContent = `${pct}%`;
    el("sbProgressFill").style.width = `${pct}%`;
    el("sbProgressSub").textContent = subText;
  }

  // 组装仅含用户已改动字段的 overrides 对象
  function buildOverrides(extra = {}) {
    const out = { ...extra };
    for (const m of SLIDER_META) {
      if (touched.has(m.key)) {
        out[m.key] = Number(el(m.id).value);
      }
    }
    return out;
  }

  // 刷新左栏只读初始快照参数与滑块读数
  function renderLeftPanel() {
    if (!baseline) return;
    const isField = baseline.kind === "field";
    el("sbTabFlight").classList.toggle("is-on", !isField);
    el("sbTabField").classList.toggle("is-on", isField);
    el("sbFlightPickerWrap").hidden = isField;
    el("sbFieldPickerGroup").hidden = !isField;
    el("sbRightModeTabs").hidden = !isField;

    el("sbObjLine").innerHTML = isField
      ? `对象 <b>${baseline.fieldCode} · ${baseline.fieldName}</b> · 中心距轨 <b>${baseline.centerTrackDist ?? baseline.currentDist} m</b> · 每次推演 20 次`
      : `对象 <b>${baseline.title}</b> · 快照 <b>${baseline.sourceClock}</b> · 预测 60 秒 · 每次推演 20 次`;

    const idText = baseline.registered
      ? "已报备 · 可联系飞手"
      : (baseline.contactable ? "未报备 · 已人工联系" : "未报备 · 身份待核验");
    const stText = baseline.stationName ? `${baseline.stationName}（${Math.round(baseline.stationDist)} m）` : "无邻近站点";
    el("sbRawKvBox").innerHTML = `
      <div class="sb-kv"><span>快照时刻 / 位置</span><b>${baseline.sourceClock} · 距${baseline.sectionName} ${baseline.currentDist} m</b></div>
      <div class="sb-kv"><span>起始电量（原值）</span><b>${Number(baseline.battery).toFixed(2)} %</b></div>
      <div class="sb-kv"><span>挂载载荷（原值）</span><b>${Number(baseline.payload).toFixed(2)} kg</b></div>
      <div class="sb-kv"><span>快照风场</span><b>${Number(baseline.windSpeed).toFixed(1)} m/s · 吹向 ${Math.round(baseline.windBearing)}°</b></div>
      <div class="sb-kv"><span>作业阶段</span><b>${baseline.passLabel}</b></div>
      <div class="sb-kv"><span>身份 / 最近站点</span><b>${idText} · ${stText}</b></div>
    `;

    el("sandboxSourceSummary").textContent = isField
      ? `已载入候选田块 ${baseline.fieldCode}（${baseline.fieldName}），可查看多条件风险画像或调节条件跑 20 次推演。`
      : `已复制 ${baseline.sourceClock} 的 ${baseline.title} 原始精度快照，沙盘推演与后台实时监测完全隔离。`;

    for (const m of SLIDER_META) {
      const input = el(m.id);
      const valNode = el(m.valId);
      if (!input) continue;
      const baseVal = Number(baseline[m.key] ?? 0);
      const curVal = touched.has(m.key) ? Number(input.value) : baseVal;
      if (!touched.has(m.key)) input.value = String(baseVal);
      if (valNode) {
        if (m.key === "trainShiftSec") {
          valNode.textContent = `${curVal > 0 ? "+" : ""}${curVal.toFixed(0)} s`;
        } else {
          valNode.textContent = `${curVal.toFixed(m.digits)} ${m.unit}`.replace(" °", "°").replace(" %", "%");
        }
      }
    }
  }

  // 绘制中间二维轨迹对照画布 + 60 秒距轨曲线（支持流式逐条叠加 20 条扰动线及单条样本高亮）
  function renderCenterStage() {
    if (!baseline || !analysis) return;
    const eff = analysis.effectiveParams || baseline;
    const curves = analysis.methodCurves || {};
    const simA = analysis.simA;
    const simB = (selectedMethod && curves[selectedMethod]) || analysis.simB || simA;
    const showRoute = baseline.kind === "field" && el("showWorkRoute").checked;

    el("showWorkRoute").disabled = baseline.kind !== "field";
    if (baseline.kind !== "field") el("showWorkRoute").checked = false;
    el("routeHint").textContent = baseline.kind === "field" ? "黄线 · 田内往返航线" : "候选田块可用";

    const methodRow = analysis.cards?.actionCard?.methods?.find(r => r.key === selectedMethod);
    const bLabel = methodRow ? `${methodRow.tierTag}·${methodRow.label}` : "选中处置方案";
    el("sbStageTitle").textContent = showRoute
      ? `${baseline.fieldCode} · ${baseline.fieldName} 田界与计划往返航线`
      : `${baseline.title} · 不干预基准 vs ${bLabel}`;
    el("sbLegendCoopText").textContent = `选中方案：${bLabel}`;

    const pathsToDraw = !analysis.quickOnly && analysis.ensemblePaths
      ? analysis.ensemblePaths
      : (liveStreamPaths.length ? liveStreamPaths : null);
    el("sbLegendBandItem").hidden = !pathsToDraw;

    const runsPool = analysis.sampleRuns || liveStreamRuns;
    const hlRun = highlightRunIdx !== null ? runsPool.find(r => r.index === highlightRunIdx) : null;

    el("sbCapReadout").textContent =
      `可用空速上限 V_cap = ${Number(simA.cap).toFixed(2)} m/s · 风场 ${Number(eff.windSpeed).toFixed(1)} m/s（${physics.formatBearingText(eff.windBearing)}）`
      + (hlRun ? ` · 当前高亮第 #${hlRun.index + 1} 次样本` : "");

    // 同步 0–60 秒共享播放时间轴读数
    const sliderEl = el("sbTimeSlider");
    if (sliderEl) sliderEl.value = String(timelineSec);
    const secTextEl = el("sbTimeSecText");
    if (secTextEl) secTextEl.textContent = `+${timelineSec}s`;
    const sA = simA.secSamples?.[Math.min(timelineSec, (simA.secSamples.length || 1) - 1)];
    const sB = simB.secSamples?.[Math.min(timelineSec, (simB.secSamples.length || 1) - 1)];
    const distTextEl = el("sbTimeDistText");
    if (distTextEl && sA && sB) {
      distTextEl.textContent = `不干预 ${sA.dist.toFixed(1)} m ｜ ${bLabel} ${sB.dist.toFixed(1)} m`;
    }

    // 计算处置方案在轨外受控停桨或撤离终点的地图标注气泡
    let calloutText = null, calloutCoord = null;
    if (methodRow && selectedMethod !== "none" && Array.isArray(simB.pathLL) && simB.pathLL.length > 2) {
      calloutCoord = simB.pathLL[simB.pathLL.length - 1];
      if (["controlled_land", "brake_land", "capture"].includes(methodRow.effect)) {
        const clrTxt = methodRow.clearedMedianSec ? `约 ${methodRow.clearedMedianSec}s 后` : "";
        calloutText = `${methodRow.label}：${clrTxt}在轨外 ${simB.endDist}m 受控停桨`;
      } else {
        calloutText = `${methodRow.label}：+60s 撤至距轨 ${simB.endDist}m`;
      }
    }

    const snapForCanvas = {
      ...baseline,
      startCoord: eff.startCoord || baseline.startCoord,
      showRoute
    };
    window.CloseupGraphics.renderSandboxComparison(
      el("sandboxMapCanvas"),
      el("sandboxTrendCanvas"),
      snapForCanvas,
      simA,
      simB,
      { speed: eff.windSpeed, bearing: eff.windBearing },
      {
        envelope: analysis.quickOnly ? null : analysis.envelope,
        ensemblePaths: pathsToDraw,
        highlightPath: hlRun?.pathLL || null,
        highlightDists: hlRun?.dists || null,
        cursorSec: timelineSec,
        calloutText,
        calloutCoord
      }
    );
  }

  // 构建 20 次逐条实算样本表格 HTML（流式计算中与计算完成后共用）
  function buildSampleRunsTableHtml(runs) {
    if (!runs || !runs.length) return "";
    const rows = runs.map(r => {
      const isHl = highlightRunIdx === r.index;
      const tag = r.trainConflict
        ? `<span class="tone-high">交叠 ${r.trainConflict}</span>`
        : r.ttc30 !== null
          ? `<span class="tone-high">${r.ttc30.toFixed(1)}s 入30m</span>`
          : r.ttc100 !== null
            ? `<span class="tone-warn">${r.ttc100 === 0 ? "已在带内" : r.ttc100.toFixed(1) + "s 入100m"}</span>`
            : `<span class="tone-normal">未入100m带</span>`;
      const dxSign = r.dx >= 0 ? "+" : "";
      const dySign = r.dy >= 0 ? "+" : "";
      return `
        <tr class="sb-run-tr ${isHl ? "is-hl" : ""}" data-sb-run="${r.index}" title="点击在地图与距轨曲线上单独高亮第 #${r.index + 1} 次推演轨迹">
          <td>#${r.index + 1}${r.isBaseline ? "(基准)" : ""}</td>
          <td>${r.windSpeed.toFixed(1)}m/s · ${r.windBearing.toFixed(0)}°</td>
          <td>${dxSign}${r.dx}m, ${dySign}${r.dy}m</td>
          <td><b>${r.minDist} m</b></td>
          <td>${tag}</td>
        </tr>
      `;
    }).join("");
    return `
      <div class="sb-runs-scroll">
        <table class="sb-runs-table">
          <thead><tr><th>次序</th><th>扰动风况</th><th>定位偏差</th><th>最近距轨</th><th>判定结果</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;
  }

  // 流式计算进行中时，实时刷新右侧“正在逐条实算的 20 次样本表”
  function renderLiveStreamingPanel() {
    if (baseline?.kind === "field" && rightFieldView === "profile") return;
    if (analysis && !analysis.quickOnly && analysis.cards) return;
    el("sbFieldCards").hidden = true;
    el("sbFlightCards").hidden = false;
    el("sbFlightCards").innerHTML = `
      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head">
          <span>20 次扰动推演实时计算明细（已算 ${liveStreamRuns.length}/20 条）</span>
          <span class="muted-hint">0.1s 步长物理积分</span>
        </header>
        ${buildSampleRunsTableHtml(liveStreamRuns) || "<div class='muted-hint'>正在初始化第 1 条基准轨迹……</div>"}
      </section>
    `;
  }

  // 渲染右侧四张结论卡片（含可展开、可点选高亮的 20 次逐条实算明细表）
  function renderFlightFourCards() {
    const cards = analysis?.cards;
    if (!cards) {
      renderLiveStreamingPanel();
      return;
    }
    const { riskCard, whyCard, whenCard, actionCard } = cards;
    const sampleRuns = analysis.sampleRuns || [];
    const v1ReasonsHtml = (riskCard.v1Reasons || []).map(r => `<li>${r}</li>`).join("");
    const v2ReasonsHtml = (riskCard.v2Reasons || []).map(r => `<li>${r}</li>`).join("");

    const factorsHtml = (whyCard.factors || []).slice(0, 5).map(f => `
      <div class="sb-fbar-row" title="${f.text}">
        <span class="sb-fbar-label">${f.label}</span>
        <div class="sb-fbar-track"><i style="width:${f.barPct}%"></i></div>
        <span class="sb-fbar-tag">${f.rankTag || f.impact.toFixed(2)}</span>
      </div>
    `).join("");

    let whenMain = "20 次扰动推演在未来 60 秒内均未进入 100 m 近轨带";
    let barLeft = 0, barWidth = 0, medLeft = -1;
    if (whenCard.ttc100Earliest !== null && whenCard.ttc100Earliest !== undefined) {
      const e = Number(whenCard.ttc100Earliest);
      const l = Number(whenCard.ttc100Latest ?? e);
      const m = Number(whenCard.ttc100Median ?? e);
      whenMain = e === 0 && l === 0
        ? `当前已位于 100 m 近轨带内（带内中位停留 ${whenCard.dwell100Median} 秒）`
        : `约 <b>${e.toFixed(1)}–${l.toFixed(1)} 秒</b>后进入 100 m 近轨带（中位 <b>${m.toFixed(1)} 秒</b>）`;
      barLeft = Math.max(0, Math.min(100, (e / 60) * 100));
      barWidth = Math.max(3, Math.min(100 - barLeft, ((l - e) / 60) * 100));
      medLeft = Math.max(0, Math.min(100, (m / 60) * 100));
    }
    const baseTtcNote = whenCard.baselineTtc100 === null
      ? "零扰动基准线：60 秒内未预计入 100 m 带"
      : whenCard.baselineTtc100 === 0
        ? "零扰动基准线：起点已在 100 m 带内"
        : `零扰动基准线：预计 ${Number(whenCard.baselineTtc100).toFixed(1)} 秒后进入 100 m 带`;

    const feasibleRows = actionCard.methods.filter(m => m.feasible);
    const blockedRows = actionCard.methods.filter(m => !m.feasible);
    const topRows = feasibleRows.slice(0, 4);
    const restFeasible = feasibleRows.slice(4);

    const tableRowsHtml = topRows.map(m => {
      const isPick = m.key === selectedMethod;
      const clr = m.clearedMedianSec !== null ? `≈${m.clearedMedianSec}s` : "—";
      return `
        <tr class="sb-method-tr ${isPick ? "is-picked" : ""} ${m.recommended ? "is-rec-tr" : ""}" data-sb-pick="${m.key}">
          <td>${m.recommended ? "★ " : ""}${m.label} <small class="muted-hint">(${m.tierTag})</small></td>
          <td>${m.resolveText}</td>
          <td>${clr}</td>
          <td>${m.levelAfter}</td>
        </tr>
      `;
    }).join("");

    const restFeasibleHtml = restFeasible.map(m =>
      `<div class="sb-rest-item" data-sb-pick="${m.key}">· <span class="sb-link-like">${m.label}（${m.tierTag}）</span>：化解 ${m.resolveText}，最近中位 ${m.minDistMedian} m，处置后${m.levelAfter}（点此在地图预览）</div>`
    ).join("");
    const blockedHtml = blockedRows.map(m =>
      `<div class="sb-blocked-item">· 不可用：${m.label}（${m.blockedBy.join("；")}）</div>`
    ).join("");

    const isFlight = baseline.kind === "flight";
    const execBtnHtml = isFlight
      ? `<button type="button" class="btn-primary btn-compact" id="btnSbExecLive">送回实时监测执行此方案</button>`
      : `<button type="button" class="btn-primary btn-compact" id="btnSbSpawnFromSim">以此条件试飞（加入实时监测）</button>`;

    const runMetaNote = analysis.totalPhysicsRuns
      ? `本轮实际完成 ${analysis.totalPhysicsRuns} 条 60s×0.1s 物理轨迹积分（耗时 ${(analysis.elapsedMs / 1000).toFixed(1)}s）`
      : "";

    // 若用户修改过滑块，定量展示“当前调参结果 vs 未改参初始快照基线”的变化量对比
    let baseDiffHtml = "";
    if (touched.size > 0 && initialBaselineSummary) {
      const b0 = initialBaselineSummary;
      const changedDesc = SLIDER_META
        .filter(m => touched.has(m.key))
        .map(m => {
          const diff = Number(el(m.id).value) - Number(baseline[m.key] ?? 0);
          return `${m.label}${diff >= 0 ? "+" : ""}${diff.toFixed(m.digits)}${m.unit}`;
        })
        .join("、");
      const d100 = riskCard.count100 - b0.count100;
      const d30 = riskCard.count30 - b0.count30;
      const dMin = +(analysis.simA.minDist - b0.minDist).toFixed(1);
      const fmtDelta = n => (n === 0 ? "不变" : n > 0 ? `+${n}` : `${n}`);
      baseDiffHtml = `
        <div class="sb-base-diff">
          <div>相比初始基线（已调 <b>${changedDesc}</b>）：</div>
          <div>定级 <b>${b0.levelText} → ${riskCard.levelText}</b> ｜ 入100m <b>${b0.count100}/${b0.sampleCount} → ${riskCard.count100}/${riskCard.sampleCount}</b>(${fmtDelta(d100)}) ｜ 入30m <b>${b0.count30}/${b0.sampleCount} → ${riskCard.count30}/${riskCard.sampleCount}</b>(${fmtDelta(d30)}) ｜ 基准最近距轨 <b>${b0.minDist}m → ${analysis.simA.minDist}m</b>(${dMin > 0 ? "+" : ""}${dMin}m)</div>
        </div>
      `;
    }

    el("sbFlightCards").innerHTML = `
      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head">
          <span>1. 风险多高</span>
          <span class="muted-hint">可信度：${riskCard.confidence.level}</span>
        </header>
        <div class="sb-risk-hero">
          <span class="risk-pill ${riskTone(riskCard.levelKey)} sb-big-pill">${riskCard.levelText}</span>
          <span class="sb-count-line">${riskCard.summaryLine}</span>
        </div>
        ${baseDiffHtml}
        ${runMetaNote ? `<div class="sb-card-note" style="margin-top:2px;">${runMetaNote}</div>` : ""}
        <details class="more-data" ${highlightRunIdx !== null ? "open" : ""}>
          <summary>查看 20 次扰动逐条实算明细（点任意行在地图高亮）</summary>
          ${buildSampleRunsTableHtml(sampleRuns)}
        </details>
        <details class="more-data">
          <summary>判断依据与两版模型对照</summary>
          <div class="muted-hint" style="margin-top:4px;">当前定级（与实时监测一致的第一版规则）：<b>${riskCard.levelText}</b></div>
          <ul class="reason-list">${v1ReasonsHtml}</ul>
          <div class="muted-hint" style="margin-top:5px;">20 次扰动统计定级对照（第二版规则）：<b>${riskCard.v2LevelText}</b></div>
          <ul class="reason-list">${v2ReasonsHtml}</ul>
        </details>
      </section>

      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head">
          <span>2. 为什么会产生风险</span>
          <span class="muted-hint">单因素敏感性排序</span>
        </header>
        <div class="sb-fbars">${factorsHtml}</div>
        <div class="sb-card-note">${whyCard.headline}</div>
      </section>

      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head">
          <span>3. 预计什么时候发生</span>
          <span class="muted-hint">未来 0–60 秒窗口</span>
        </header>
        <div class="sb-when-text">${whenMain}</div>
        <div class="sb-timebar">
          <div class="sb-timebar-range" style="left:${barLeft}%;width:${barWidth}%" ${barWidth === 0 ? "hidden" : ""}></div>
          <div class="sb-timebar-med" style="left:${medLeft}%" ${medLeft < 0 ? "hidden" : ""}></div>
        </div>
        <div class="sb-timebar-ticks"><span>0s</span><span>+30s</span><span>+60s</span></div>
        <div class="sb-card-note">${baseTtcNote}</div>
      </section>

      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head">
          <span>4. 怎么处置</span>
          <span class="sb-est-tag">${actionCard.estimateLabel}</span>
        </header>
        <table class="sb-compare-table sb-action-table">
          <thead><tr><th>方案（点行看地图轨迹）</th><th>化解</th><th>脱险</th><th>处置后</th></tr></thead>
          <tbody>${tableRowsHtml}</tbody>
        </table>
        <div class="sb-card-note">${actionCard.recommendReason}</div>
        <details class="more-data">
          <summary>其余方案与不可用原因（${restFeasible.length + blockedRows.length} 项）</summary>
          <div class="sb-rest-wrap">${restFeasibleHtml}${blockedHtml}</div>
        </details>
        <div class="sb-handoff-bar">
          <label class="check-row compact-check">
            <input type="checkbox" id="sbSyncWindChk" />
            <span>回传时同步沙盘风场（${Number(analysis.effectiveParams.windSpeed).toFixed(1)} m/s · ${Math.round(analysis.effectiveParams.windBearing)}°）</span>
          </label>
          <div class="sb-handoff-btns">
            <button type="button" class="btn-subtle btn-compact" id="btnSbOverlayOnly">仅带回预测线对照</button>
            ${execBtnHtml}
          </div>
          <div id="sbConfirmBox" class="sb-confirm-box" hidden></div>
          <div id="sbHandoffMsg" class="muted-hint"></div>
        </div>
      </section>
    `;
  }

  // 渲染候选田块模式右侧四张「田块风险画像」卡片
  function renderFieldProfileCards() {
    const box = el("sbFieldCards");
    if (!fieldProfile) {
      box.innerHTML = `<div class="panel-card"><div class="muted-hint">正在计算该候选田块在多风速 × 多风向 × 多电量 × 6 个出发航段下的风险画像……</div></div>`;
      return;
    }
    const pf = fieldProfile;
    if (!pf.runs) {
      box.innerHTML = `
        <section class="panel-card sb-ans-card">
          <header class="sb-ans-head"><span>1. 这块田风险多高</span><span class="muted-hint">${pf.code}</span></header>
          <div class="sb-when-text"><b>${pf.status}</b>（航线距地面露头铁路最近 ${pf.routeTrackDist ?? pf.centerTrackDist} m）</div>
          <div class="sb-card-note">${pf.dataNote}</div>
          <div class="sb-handoff-btns" style="margin-top:8px;">
            <button type="button" class="btn-primary btn-compact" id="btnSbSpawnFieldDirect">在此田块试飞一架（加入实时监测）</button>
          </div>
        </section>
      `;
      return;
    }

    const useCoreMetric = Boolean(pf.routeInsideNearBand);
    const metricTitle = useCoreMetric ? "进 30m 核心区" : "进 100m 近轨带";
    const rankStr = pf.rank
      ? `<span class="sb-rank-badge">风险排名 第 ${pf.rank} / ${pf.evaluatedTotal || "已评估"} 块</span><span>航线最近距轨 ${pf.routeTrackDist} m</span>`
      : `<b>${pf.status}</b>（航线最近距轨 ${pf.routeTrackDist} m）`;
    const p100Pct = Math.round((pf.p100 || 0) * 100);
    const p30Pct = Math.round((pf.p30 || 0) * 100);
    const pTrPct = Math.round((pf.pTrain || 0) * 100);

    const worstHtml = (pf.worstConditions || []).map(c => {
      const rate = Math.round((useCoreMetric ? c.p30 : c.p100) * 100);
      return `
        <div class="sb-fbar-row">
          <span class="sb-fbar-label">${c.windSpeed}m/s · ${c.windBearing}° · ${c.battery}%</span>
          <div class="sb-fbar-track"><i style="width:${Math.max(6, rate)}%"></i></div>
          <span class="sb-fbar-tag">${rate}%</span>
        </div>
      `;
    }).join("");

    const segsHtml = (pf.segments || []).map(s => {
      const rate = Math.round((useCoreMetric ? s.p30 : s.p100) * 100);
      return `<span class="sb-seg-pill">${s.pass}：${metricTitle} <b>${rate}%</b>（最近 ${s.minDist}m）</span>`;
    }).join("");

    const rep = pf.representative;
    const repPass = rep?.pass || rep?.startPass || "第 1 趟";
    const repHtml = rep
      ? `<div>风速 <b>${rep.windSpeed} m/s</b> · 吹向 <b>${rep.windBearing}°</b> · 电量 <b>${rep.battery}%</b> · <b>${repPass}</b>出发 → 最近距轨 <b>${rep.minDist} m</b></div>`
      : `<div>全部组合均保持在安全范围外</div>`;

    box.innerHTML = `
      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head"><span>1. 这块田风险多高</span><span class="muted-hint">共 ${pf.runs} 次网格推演</span></header>
        <div class="sb-when-text">${rankStr}</div>
        <div style="font-size:12px;margin-top:4px;">${pf.runs} 次推演中 <b>${p100Pct}%</b> 入 100m 带 · <b>${p30Pct}%</b> 入 30m 核心区 · 列车交叠 <b>${pTrPct}%</b></div>
        <div class="sb-card-note">${pf.dataNote}</div>
      </section>

      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head"><span>2. 什么条件下容易出问题</span><span class="muted-hint">按${metricTitle}统计</span></header>
        <div class="sb-fbars">${worstHtml || "<div class='muted-hint'>无入带风险组合</div>"}</div>
        <div class="sb-card-note">${useCoreMetric ? "该田块部分作业航线本身位于 100m 带内，改按“进 30m 核心区”区分高危风况组合。" : "风速 + 风吹向 + 低电量组合统计的前三类易发条件。"}</div>
      </section>

      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head"><span>3. 哪段航线容易出问题</span><span class="muted-hint">按田内往返趟次</span></header>
        <div class="sb-seg-grid">${segsHtml}</div>
      </section>

      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head"><span>4. 代表性最不利记录</span><span class="muted-hint">可载入地图或现场试飞</span></header>
        <div style="font-size:12px;line-height:1.5;">${repHtml}</div>
        <div class="sb-handoff-btns" style="margin-top:8px;">
          <button type="button" class="btn-subtle btn-compact" id="btnSbReplayRep" ${rep ? "" : "disabled"}>在沙盘载入此工况</button>
          <button type="button" class="btn-primary btn-compact" id="btnSbSpawnRep">以此条件试飞（加入实时监测）</button>
        </div>
        <div id="sbFieldMsg" class="muted-hint" style="margin-top:4px;"></div>
      </section>
    `;
  }

  function renderRightPanel() {
    const isField = baseline?.kind === "field";
    const showProfile = isField && rightFieldView === "profile";
    el("sbRightTabProfile").classList.toggle("is-on", showProfile);
    el("sbRightTabSim").classList.toggle("is-on", !showProfile);
    el("sbFieldCards").hidden = !showProfile;
    el("sbFlightCards").hidden = showProfile;
    if (showProfile) renderFieldProfileCards();
    else renderFlightFourCards();
  }

  function renderAll() {
    renderLeftPanel();
    renderCenterStage();
    renderRightPanel();
  }

  // 拖动滑块期间使用独立序号快速预览双线（20ms），绝不打断或锁死完整推演按钮
  async function runQuickPreview(extraOverrides = {}) {
    if (!baseline) return;
    const myQuick = ++quickSeq;
    try {
      const res = await fetch("/api/v1/sandbox/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          snapshotToken: baseline.snapshotToken,
          overrides: buildOverrides(extraOverrides),
          selectedMethod,
          samples: 20,
          quickOnly: true
        })
      });
      const data = await res.json();
      if (myQuick !== quickSeq || !res.ok) return;
      analysis = analysis && analysis.cards
        ? { ...analysis, quickOnly: true, effectiveParams: data.effectiveParams, simA: data.simA, simB: data.simB, methodCurves: data.methodCurves }
        : data;
      if (!selectedMethod) selectedMethod = data.selectedMethod;
      renderCenterStage();
    } catch (_err) {
      // 快速预览静默降级，由完整流式推演兜底
    }
  }

  // 启动后端 NDJSON 流式 20 次完整推演，实时刷新进度条、地图扰动线簇与逐条实算明细表
  async function runFullStream(extraOverrides = {}) {
    if (!baseline) return;
    streamController?.abort();
    const controller = new AbortController();
    streamController = controller;
    const myStream = ++streamSeq;

    highlightRunIdx = null;
    liveStreamPaths = [];
    liveStreamRuns = [];
    if (analysis) analysis = { ...analysis, quickOnly: true, cards: null };

    setStatus("正在流式实算 20 次扰动与方案评估…");
    setProgress(true, "正在初始化物理推演引擎…", 2, "准备 20 组阵风/风向/定位误差随机样本");
    renderRightPanel();

    try {
      const res = await fetch("/api/v1/sandbox/analyze-stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: controller.signal,
        body: JSON.stringify({
          snapshotToken: baseline.snapshotToken,
          overrides: buildOverrides(extraOverrides),
          selectedMethod,
          samples: 20,
          quickOnly: false
        })
      });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        throw new Error(errBody.detail || "推演流启动失败");
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        if (myStream !== streamSeq) return;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() || "";

        for (const line of lines) {
          if (!line.trim()) continue;
          const ev = JSON.parse(line);
          if (myStream !== streamSeq) return;

          if (ev.type === "init") {
            analysis = {
              quickOnly: true,
              effectiveParams: ev.effectiveParams,
              simA: ev.simA,
              simB: ev.methodCurves[selectedMethod] || Object.values(ev.methodCurves)[0] || ev.simA,
              methodCurves: ev.methodCurves
            };
            renderCenterStage();
          } else if (ev.type === "sample") {
            liveStreamRuns.push(ev.run);
            liveStreamPaths.push(ev.run.pathLL);
            const r = ev.run;
            setProgress(
              true,
              `阶段 1/3 · 正在实算基准扰动轨迹 ${ev.done}/${ev.total}`,
              ev.progressPct,
              `#${r.index + 1} 风况 ${r.windSpeed.toFixed(1)}m/s·${r.windBearing.toFixed(0)}° · 定位(${r.dx}m,${r.dy}m) → 最近距轨 ${r.minDist} m`
            );
            renderCenterStage();
            renderLiveStreamingPanel();
          } else if (ev.type === "factor") {
            setProgress(
              true,
              `阶段 2/3 · 单因素敏感性对比 ${ev.done}/${ev.total}（${ev.label} × 40 次）`,
              ev.progressPct,
              ev.text
            );
          } else if (ev.type === "method") {
            setProgress(
              true,
              `阶段 3/3 · 驱离方案 20 次评估 ${ev.done}/${ev.total}（${ev.label}）`,
              ev.progressPct,
              `方案「${ev.label}」20 次扰动试算结果：化解 ${ev.resolveText}`
            );
          } else if (ev.type === "done") {
            analysis = ev.result;
            selectedMethod = ev.result.selectedMethod;
            if (touched.size === 0 && ev.result.cards?.riskCard) {
              const rc = ev.result.cards.riskCard;
              initialBaselineSummary = {
                levelText: rc.levelText,
                count100: rc.count100,
                count30: rc.count30,
                countTrain: rc.countTrain,
                sampleCount: rc.sampleCount,
                minDist: ev.result.simA.minDist
              };
            }
            setProgress(false);
            setStatus(`实算完成：共 ${ev.result.totalPhysicsRuns} 轮轨迹积分（${(ev.result.elapsedMs / 1000).toFixed(1)}s）`);
            renderAll();
          }
        }
      }
    } catch (err) {
      if (controller.signal.aborted || myStream !== streamSeq) return;
      setProgress(false);
      setStatus(err.message || "推演请求中断，请点击「开始推演」重试");
    }
  }

  // 从实时监测复制指定（或当前选中）在飞架次
  async function captureLiveTarget(targetId = null) {
    entryMode = "flight";
    const liveFrame = hooks.getLiveFrame?.();
    const pickId = targetId || liveFrame?.selectedTargetId || liveFrame?.targets?.[0]?.id || "B";
    syncLiveTargetDropdown(pickId);
    setStatus("正在复制原始精度快照…");
    try {
      const res = await fetch("/api/v1/sandbox/capture/flight", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ targetId: pickId })
      });
      const snap = await res.json();
      if (!res.ok) throw new Error(snap.detail || "复制在飞目标失败");
      baseline = snap;
      initialBaselineSummary = null;
      stopTimeline();
      timelineSec = 0;
      touched.clear();
      selectedMethod = null;
      highlightRunIdx = null;
      analysis = null;
      renderLeftPanel();
      await runFullStream();
    } catch (err) {
      setProgress(false);
      setStatus(err.message || "当前无可复制的在飞目标");
    }
  }

  // 载入 157 处候选田块之一并同时拉取多条件画像 + 流式 20 次推演
  async function captureCandidateField(fieldCode) {
    if (!fieldCode) return;
    entryMode = "field";
    fieldProfile = null;
    if (![...el("sandboxFieldSelect").options].some(o => o.value === fieldCode)) {
      el("sandboxFieldFilter").value = "all";
      populateFieldSelect();
    }
    el("sandboxFieldSelect").value = fieldCode;
    setStatus(`正在载入候选田块 ${fieldCode}…`);
    try {
      const res = await fetch("/api/v1/sandbox/capture/field", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fieldCode })
      });
      const snap = await res.json();
      if (!res.ok) throw new Error(snap.detail || "载入候选田块失败");
      baseline = snap;
      initialBaselineSummary = null;
      stopTimeline();
      timelineSec = 0;
      touched.clear();
      selectedMethod = null;
      highlightRunIdx = null;
      analysis = null;
      renderLeftPanel();
      renderRightPanel();
      const profPromise = fetch(`/api/v1/sandbox/field-profile/${encodeURIComponent(fieldCode)}`)
        .then(r => (r.ok ? r.json() : null))
        .then(pf => {
          if (baseline?.fieldCode === fieldCode && pf) {
            fieldProfile = pf;
            renderRightPanel();
          }
        });
      await Promise.all([runFullStream(), profPromise]);
    } catch (err) {
      setProgress(false);
      setStatus(err.message || "载入候选田块失败");
    }
  }

  // 送回实时监测（overlay 仅带回预测线 / execute 原机执行 / spawn_field 田块试飞）
  async function submitHandoff(mode, confirmed = false, customOverrides = null) {
    if (!baseline) return;
    const msgEl = el("sbHandoffMsg") || el("sbFieldMsg");
    const confirmBox = el("sbConfirmBox");
    const syncWind = Boolean(el("sbSyncWindChk")?.checked);
    if (msgEl) msgEl.textContent = "正在与实时监测同步…";
    try {
      const res = await fetch("/api/v1/sandbox/handoff", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          snapshotToken: baseline.snapshotToken,
          mode,
          selectedMethod: selectedMethod || analysis?.selectedMethod || "gps_spoof",
          overrides: customOverrides || buildOverrides(),
          syncWind,
          confirmed
        })
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "回传实时监测失败");
      if (data.needsConfirm && confirmBox) {
        confirmBox.hidden = false;
        confirmBox.innerHTML = `
          <div class="sb-confirm-text">${data.message}</div>
          <div class="sb-handoff-btns" style="margin-top:6px;">
            <button type="button" class="btn-subtle btn-xs" id="btnSbCancelConfirm">取消</button>
            <button type="button" class="btn-warn btn-xs" id="btnSbDoConfirm">确认按现场当前状态执行</button>
          </div>
        `;
        if (msgEl) msgEl.textContent = "";
        return;
      }
      if (confirmBox) confirmBox.hidden = true;
      if (msgEl) msgEl.textContent = "";
      hooks.onHandoffSuccess?.(data);
    } catch (err) {
      if (msgEl) msgEl.textContent = err.message || "回传操作未完成";
    }
  }

  function populateFieldSelect() {
    const cat = el("sandboxFieldFilter").value;
    const list = cat === "all" ? candidateFields : candidateFields.filter(f => f.category === cat);
    el("sandboxFieldSelect").innerHTML = list
      .map(f => `<option value="${f.code}">${f.code} · ${f.name}（${f.innerBand || f.category}）</option>`)
      .join("");
  }

  function syncLiveTargetDropdown(preferredId = null) {
    const sel = el("sbLiveTargetPick");
    if (!sel) return;
    const targets = hooks.getLiveFrame?.()?.targets || [];
    if (!targets.length) {
      sel.innerHTML = `<option value="">当前无在空目标</option>`;
      return;
    }
    const cur = preferredId || sel.value || hooks.getLiveFrame?.()?.selectedTargetId || targets[0].id;
    sel.innerHTML = targets
      .map(t => `<option value="${t.id}" ${t.id === cur ? "selected" : ""}>${t.id} · ${t.title}（${t.risk?.levelText || "常态"}）</option>`)
      .join("");
  }

  function bindEvents() {
    populateFieldSelect();

    el("sbTabFlight").addEventListener("click", () => {
      if (entryMode !== "flight" || !baseline || baseline.kind !== "flight") {
        captureLiveTarget(el("sbLiveTargetPick")?.value || null);
      }
    });
    el("sbTabField").addEventListener("click", () => {
      rightFieldView = "profile";
      const code = el("sandboxFieldSelect").value || candidateFields[0]?.code;
      if (code) captureCandidateField(code);
    });
    el("sbLiveTargetPick").addEventListener("change", e => {
      if (e.target.value) captureLiveTarget(e.target.value);
    });
    el("btnCloneFromLive").addEventListener("click", () => {
      const liveSel = hooks.getLiveFrame?.()?.selectedTargetId;
      captureLiveTarget(liveSel || el("sbLiveTargetPick")?.value || null);
    });

    el("sandboxFieldFilter").addEventListener("change", () => {
      populateFieldSelect();
      if (el("sandboxFieldSelect").value) captureCandidateField(el("sandboxFieldSelect").value);
    });
    el("sandboxFieldSelect").addEventListener("change", () => {
      if (el("sandboxFieldSelect").value) captureCandidateField(el("sandboxFieldSelect").value);
    });
    el("showWorkRoute").addEventListener("change", renderCenterStage);

    // 地图与 60 秒曲线共享的播放/拖动时间轴及点击曲线跳转秒数
    el("btnSbPlayTimeline").addEventListener("click", toggleTimeline);
    el("sbTimeSlider").addEventListener("input", e => {
      stopTimeline();
      timelineSec = Number(e.target.value) || 0;
      renderCenterStage();
    });
    el("sandboxTrendCanvas").addEventListener("pointerdown", e => {
      if (!analysis) return;
      const rect = e.currentTarget.getBoundingClientRect();
      const padL = 44, padR = 16;
      const ratio = (e.clientX - rect.left - padL) / Math.max(1, rect.width - padL - padR);
      stopTimeline();
      timelineSec = Math.max(0, Math.min(60, Math.round(ratio * 60)));
      renderCenterStage();
    });

    el("sbRightTabProfile").addEventListener("click", () => {
      rightFieldView = "profile";
      renderRightPanel();
    });
    el("sbRightTabSim").addEventListener("click", () => {
      rightFieldView = "sim";
      renderRightPanel();
    });

    for (const m of SLIDER_META) {
      const input = el(m.id);
      if (!input) continue;
      // 拖动中：中止旧流式请求，20ms 实时刷新双线轨迹
      input.addEventListener("input", () => {
        touched.add(m.key);
        streamController?.abort();
        setProgress(false);
        setStatus("调节参数中 · 松开自动重跑 20 次推演");
        renderLeftPanel();
        clearTimeout(quickTimer);
        clearTimeout(autoFullTimer);
        quickTimer = setTimeout(() => runQuickPreview(), 80);
      });
      // 松开滑块：350ms 防抖后自动启动新一轮可见的流式 20 次完整推演
      input.addEventListener("change", () => {
        clearTimeout(autoFullTimer);
        autoFullTimer = setTimeout(() => {
          if (baseline?.kind === "field") rightFieldView = "sim";
          runFullStream();
        }, 300);
      });
    }

    el("btnRunSandboxFull").addEventListener("click", () => {
      clearTimeout(quickTimer);
      clearTimeout(autoFullTimer);
      if (baseline?.kind === "field") rightFieldView = "sim";
      runFullStream();
    });

    el("btnResetSandboxParams").addEventListener("click", () => {
      clearTimeout(quickTimer);
      clearTimeout(autoFullTimer);
      touched.clear();
      highlightRunIdx = null;
      renderLeftPanel();
      runFullStream();
    });

    // 右栏卡片点击委托：切换绿色处置曲线 / 点击单条 20 次样本高亮 / 送回实时监测
    el("sbCardsColumn").addEventListener("click", e => {
      const runTr = e.target.closest("[data-sb-run]");
      if (runTr) {
        const idx = Number(runTr.getAttribute("data-sb-run"));
        highlightRunIdx = highlightRunIdx === idx ? null : idx;
        renderCenterStage();
        renderRightPanel();
        return;
      }
      const pickRow = e.target.closest("[data-sb-pick]");
      if (pickRow && analysis?.methodCurves) {
        const key = pickRow.getAttribute("data-sb-pick");
        if (analysis.methodCurves[key]) {
          selectedMethod = key;
          renderCenterStage();
          renderRightPanel();
        }
        return;
      }
      if (e.target.closest("#btnSbOverlayOnly")) {
        submitHandoff("overlay", false);
      } else if (e.target.closest("#btnSbExecLive")) {
        submitHandoff("execute", false);
      } else if (e.target.closest("#btnSbDoConfirm")) {
        submitHandoff("execute", true);
      } else if (e.target.closest("#btnSbCancelConfirm")) {
        const cb = el("sbConfirmBox");
        if (cb) cb.hidden = true;
      } else if (e.target.closest("#btnSbSpawnFromSim") || e.target.closest("#btnSbSpawnFieldDirect")) {
        submitHandoff("spawn_field", true);
      } else if (e.target.closest("#btnSbReplayRep") && fieldProfile?.representative) {
        const rep = fieldProfile.representative;
        el("sbWindSpeed").value = String(rep.windSpeed);
        el("sbWindBearing").value = String(rep.windBearing);
        el("sbBattery").value = String(rep.battery);
        touched.add("windSpeed");
        touched.add("windBearing");
        touched.add("battery");
        rightFieldView = "sim";
        renderLeftPanel();
        runFullStream({ startIndex: rep.startIndex });
      } else if (e.target.closest("#btnSbSpawnRep")) {
        const rep = fieldProfile?.representative;
        const ov = rep
          ? { windSpeed: rep.windSpeed, windBearing: rep.windBearing, battery: rep.battery, startIndex: rep.startIndex }
          : buildOverrides();
        submitHandoff("spawn_field", true, ov);
      }
    });
  }

  function openWithLiveTarget(targetId = null) {
    syncLiveTargetDropdown(targetId);
    captureLiveTarget(targetId);
  }

  function openWithField(fieldCode) {
    rightFieldView = "profile";
    captureCandidateField(fieldCode);
  }

  function onEnterPage() {
    syncLiveTargetDropdown();
    if (!baseline) {
      const liveFrame = hooks.getLiveFrame?.();
      if (liveFrame?.targets?.length) {
        captureLiveTarget(liveFrame.selectedTargetId || liveFrame.targets[0].id);
      } else if (candidateFields.length) {
        captureCandidateField(candidateFields[0].code);
      }
    } else {
      renderAll();
    }
  }

  bindEvents();

  return {
    openWithLiveTarget,
    openWithField,
    onEnterPage,
    redraw: () => { if (baseline) renderAll(); },
    refreshTargets: () => syncLiveTargetDropdown()
  };
};
