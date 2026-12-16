// 第 5.2 阶段「推演沙盘」Python 后端适配器：
// 串联“现场飞机快照 / 157 处候选田块 → 可选改条件（未改字段保留原始浮点精度，修复 P01）
// → 一次跑完 20 次扰动基准、单因素归因与多方案效果对比 → 右侧四张结论卡片 → 送回实时监测对照或执行”。
window.createSandboxReader = function createSandboxReader(hooks = {}) {
  const el = id => document.getElementById(id);
  const candidateFields = window.CANDIDATE_FIELDS || [];
  const physics = window.PhysicsEngine;

  let entryMode = "flight";       // "flight" | "field"
  let rightFieldView = "profile"; // 候选田块模式下右栏子视图："profile"（长期画像） | "sim"（当前条件20次推演）
  let baseline = null;            // 服务端返回的完整精度快照元数据
  let analysis = null;            // 最近一次 /sandbox/analyze 完整返回
  let fieldProfile = null;        // 最近一次 /sandbox/field-profile/{code} 返回
  let selectedMethod = null;      // 当前在地图与曲线上对照的方案 key
  let busy = false;
  let quickTimer = null;
  let reqSeq = 0;

  // 记录用户主动拖动过的滑块键名；未拖动过的键绝不传给后端 overrides，保留原始小数精度（P01）
  const touched = new Set();

  const SLIDER_META = [
    { id: "sbWindSpeed", valId: "sbWindSpeedVal", tagId: "sbWindSpeedTag", key: "windSpeed", unit: "m/s", digits: 1 },
    { id: "sbWindBearing", valId: "sbWindBearingVal", tagId: "sbWindBearingTag", key: "windBearing", unit: "°", digits: 0 },
    { id: "sbBattery", valId: "sbBatteryVal", tagId: "sbBatteryTag", key: "battery", unit: "%", digits: 1 },
    { id: "sbPayload", valId: "sbPayloadVal", tagId: "sbPayloadTag", key: "payload", unit: "kg", digits: 1 },
    { id: "sbDelaySec", valId: "sbDelaySecVal", tagId: "sbDelaySecTag", key: "pilotDelaySec", unit: "s", digits: 1 },
    { id: "sbTrainShift", valId: "sbTrainShiftVal", tagId: "sbTrainShiftTag", key: "trainShiftSec", unit: "s", digits: 0 }
  ];

  function riskTone(levelKey) {
    return `tone-${levelKey || "normal"}`;
  }

  function setStatus(text, isBusy = false) {
    busy = isBusy;
    const tag = el("sbStatusTag");
    if (tag) tag.textContent = text || "按方案参数估算";
    const runBtn = el("btnRunSandboxFull");
    if (runBtn) runBtn.disabled = isBusy || !baseline;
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

  // 刷新左栏只读初始快照参数与滑块状态标签（未改标“原值”，已改标黄“已改 +X”）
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

    // 只读快照原值展示（精确到小数点后两位，直观印证 P01 原始精度未丢失）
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
      const tagNode = el(m.tagId);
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
      if (tagNode) {
        if (touched.has(m.key)) {
          const diff = curVal - baseVal;
          const sign = diff >= 0 ? "+" : "";
          tagNode.textContent = `已改 ${sign}${diff.toFixed(m.digits)}${m.unit}`;
          tagNode.className = "sb-delta-tag is-changed";
        } else {
          tagNode.textContent = "原值";
          tagNode.className = "sb-delta-tag";
        }
      }
    }
  }

  // 绘制中间二维轨迹对照画布 + 60 秒距轨曲线（含 20 次扰动范围黄色色带）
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
    el("sbLegendBandItem").hidden = Boolean(analysis.quickOnly);
    el("sbCapReadout").textContent =
      `可用空速上限 V_cap = ${Number(simA.cap).toFixed(2)} m/s · 风场 ${Number(eff.windSpeed).toFixed(1)} m/s（${physics.formatBearingText(eff.windBearing)}）`;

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
      analysis.quickOnly ? null : { envelope: analysis.envelope, ensemblePaths: analysis.ensemblePaths }
    );
  }

  // 渲染右侧四张结论卡片（现场飞机或“当前条件 20 次推演”子视图）
  function renderFlightFourCards() {
    const cards = analysis?.cards;
    if (!cards) {
      el("sbFlightCards").innerHTML = `<div class="panel-card"><div class="muted-hint">点击左侧「开始推演」生成 20 次扰动风险评估、影响因素排序与方案效果对比。</div></div>`;
      return;
    }
    const { riskCard, whyCard, whenCard, actionCard } = cards;

    // 卡片 1：风险多高
    const v1ReasonsHtml = (riskCard.v1Reasons || []).map(r => `<li>${r}</li>`).join("");
    const v2ReasonsHtml = (riskCard.v2Reasons || []).map(r => `<li>${r}</li>`).join("");

    // 卡片 2：为什么会产生风险
    const factorsHtml = (whyCard.factors || []).slice(0, 5).map(f => `
      <div class="sb-fbar-row" title="${f.text}">
        <span class="sb-fbar-label">${f.label}</span>
        <div class="sb-fbar-track"><i style="width:${f.barPct}%"></i></div>
        <span class="sb-fbar-tag">${f.rankTag || f.impact.toFixed(2)}</span>
      </div>
    `).join("");

    // 卡片 3：预计什么时候发生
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

    // 卡片 4：怎么处置（前 4 项主力方案直接列出，其余方案与不可用原因收起）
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
    const rankStr = pf.rank ? `排名 ${pf.rank} / ${pf.evaluatedTotal || "已评估"}` : `${pf.status}（航线最近距轨 ${pf.routeTrackDist} m）`;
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
    const repHtml = rep
      ? `<div>风速 <b>${rep.windSpeed} m/s</b> · 吹向 <b>${rep.windBearing}°</b> · 电量 <b>${rep.battery}%</b> · <b>${rep.startPass}</b>出发 → 最近距轨 <b>${rep.minDist} m</b></div>`
      : `<div>全部组合均保持在安全范围外</div>`;

    box.innerHTML = `
      <section class="panel-card sb-ans-card">
        <header class="sb-ans-head"><span>1. 这块田风险多高</span><span class="muted-hint">共 ${pf.runs} 次网格推演</span></header>
        <div class="sb-when-text"><b>${rankStr}</b></div>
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

  // 请求后端执行快速双线预览（拖动滑块时 22ms 响应）或完整 20 次推演（四张结论卡）
  async function runAnalyze(quickOnly = false, extraOverrides = {}) {
    if (!baseline) return;
    const mySeq = ++reqSeq;
    setStatus(quickOnly ? "实时预览轨迹中…" : "正在运行 20 次扰动与方案评估…", !quickOnly);
    try {
      const res = await fetch("/api/v1/sandbox/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          snapshotToken: baseline.snapshotToken,
          overrides: buildOverrides(extraOverrides),
          selectedMethod,
          samples: 20,
          quickOnly
        })
      });
      const data = await res.json();
      if (mySeq !== reqSeq) return;
      if (!res.ok) throw new Error(data.detail || "推演计算失败");
      if (quickOnly) {
        // 快速预览在 20ms 内先绘出中间地图与 60s 曲线；若有上一轮四卡片则保留至点击「开始推演」重算
        analysis = analysis && !analysis.quickOnly
          ? { ...analysis, quickOnly: true, effectiveParams: data.effectiveParams, simA: data.simA, simB: data.simB, methodCurves: data.methodCurves }
          : data;
        if (!selectedMethod) selectedMethod = data.selectedMethod;
        setStatus(analysis.cards ? "参数已改 · 点「开始推演」更新20次统计" : "已绘基准轨迹 · 正在计算20次统计…", !analysis.cards);
        renderCenterStage();
        if (!analysis.cards) el("sbFlightCards").innerHTML = `<div class="panel-card"><div class="muted-hint">基准轨迹已就绪，正在后台完成 20 次扰动推演、五因素敏感性归因与多方案效果评估……</div></div>`;
      } else {
        analysis = data;
        selectedMethod = data.selectedMethod;
        setStatus("按方案参数估算 · 已完成 20 次推演", false);
        renderAll();
      }
    } catch (err) {
      if (mySeq === reqSeq) setStatus(err.message || "推演请求失败", false);
    }
  }

  // 从实时监测复制指定（或当前选中）在飞架次
  async function captureLiveTarget(targetId = null) {
    entryMode = "flight";
    const liveFrame = hooks.getLiveFrame?.();
    const pickId = targetId || liveFrame?.selectedTargetId || liveFrame?.targets?.[0]?.id || "B";
    syncLiveTargetDropdown(pickId);
    setStatus("正在复制原始精度快照…", true);
    try {
      const res = await fetch("/api/v1/sandbox/capture/flight", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ targetId: pickId })
      });
      const snap = await res.json();
      if (!res.ok) throw new Error(snap.detail || "复制在飞目标失败");
      baseline = snap;
      touched.clear();
      selectedMethod = null;
      analysis = null;
      renderLeftPanel();
      await runAnalyze(true);
      await runAnalyze(false);
    } catch (err) {
      setStatus(err.message || "当前无可复制的在飞目标", false);
    }
  }

  // 载入 157 处候选田块之一并同时拉取多条件画像 + 20 次基准推演
  async function captureCandidateField(fieldCode) {
    if (!fieldCode) return;
    entryMode = "field";
    fieldProfile = null;
    if (![...el("sandboxFieldSelect").options].some(o => o.value === fieldCode)) {
      el("sandboxFieldFilter").value = "all";
      populateFieldSelect();
    }
    el("sandboxFieldSelect").value = fieldCode;
    setStatus(`正在载入候选田块 ${fieldCode}…`, true);
    try {
      const res = await fetch("/api/v1/sandbox/capture/field", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fieldCode })
      });
      const snap = await res.json();
      if (!res.ok) throw new Error(snap.detail || "载入候选田块失败");
      baseline = snap;
      touched.clear();
      selectedMethod = null;
      analysis = null;
      renderAll();
      await runAnalyze(true);
      // 并发请求当前风况 20 次推演与该田块的网格长期画像
      const profPromise = fetch(`/api/v1/sandbox/field-profile/${encodeURIComponent(fieldCode)}`)
        .then(r => (r.ok ? r.json() : null))
        .then(pf => {
          if (baseline?.fieldCode === fieldCode && pf) {
            fieldProfile = pf;
            renderRightPanel();
          }
        });
      await Promise.all([runAnalyze(false), profPromise]);
    } catch (err) {
      setStatus(err.message || "载入候选田块失败", false);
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
      input.addEventListener("input", () => {
        touched.add(m.key);
        renderLeftPanel();
        clearTimeout(quickTimer);
        quickTimer = setTimeout(() => runAnalyze(true), 110);
      });
    }

    el("btnRunSandboxFull").addEventListener("click", () => {
      clearTimeout(quickTimer);
      if (baseline?.kind === "field") rightFieldView = "sim";
      runAnalyze(false);
    });

    el("btnResetSandboxParams").addEventListener("click", () => {
      clearTimeout(quickTimer);
      touched.clear();
      renderLeftPanel();
      runAnalyze(false);
    });

    // 右栏卡片内点击方案行切换绿线预览 + 送回实时监测委托
    el("sbCardsColumn").addEventListener("click", e => {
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
        runAnalyze(false, { startIndex: rep.startIndex });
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
    refreshTargets: () => syncLiveTargetDropdown()
  };
};
