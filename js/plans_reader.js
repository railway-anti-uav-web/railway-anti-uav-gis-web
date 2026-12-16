// 第 5.3 阶段「作业计划」Python 后端适配器：
// 1. 严格区分“外部 UOM 报备/审批输入状态”与“铁路侧飞前风险研判及错峰协调状态”（关闭 P02 / P09）；
// 2. 联动 157 块候选田全局风险画像排名与分时风雨预测，自动置顶展示“今日飞前优先协调清单”，支持一键跳推演沙盘预演；
// 3. 打通错峰建议发送、飞手模拟回执（含天气恶化自动失效拦截）、到点自动升空排程与一键模拟提前升空（关闭 P03）；
// 4. 右侧全量事件归档支持按“秒数 + 修订号 revision”精准跳回实时监测历史快照。
window.createPlansReader = function createPlansReader(hooks = {}) {
  const el = id => document.getElementById(id);
  const candidateFields = window.CANDIDATE_FIELDS || [];
  let sortByPriority = true;
  let submitting = false;

  function setHtmlIfChanged(node, html) {
    if (node && node.__lastHtml !== html) {
      node.__lastHtml = html;
      node.innerHTML = html;
    }
  }

  function showNotice(text, isWarn = false) {
    const box = el("planFeedbackBanner");
    if (!box) return;
    box.hidden = !text;
    box.textContent = text || "";
    box.classList.toggle("is-warn", Boolean(isWarn));
  }

  async function postPlanApi(subpath, payload) {
    const live = hooks.getLiveFrame?.();
    if (!live || live.reviewMode) {
      showNotice("当前处于历史回看或尚未连接后端，请返回实时模式后操作。", true);
      return null;
    }
    if (submitting) return null;
    submitting = true;
    try {
      const res = await fetch(`/api/v1/monitor/plans/${subpath}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sessionId: live.sessionId,
          revision: live.revision,
          sourceSec: Math.trunc(live.sourceSec),
          ...payload
        })
      });
      const data = await res.json();
      if (!res.ok) {
        showNotice(data.detail || "操作未生效，请核对当前计划状态。", true);
        return null;
      }
      if (data.frame) hooks.onAcceptFrame?.(data.frame);
      if (data.message) showNotice(data.message, !data.ok);
      else showNotice("");
      return data;
    } catch (_err) {
      showNotice("与 Python 后端通信失败，请检查后端服务是否运行。", true);
      return null;
    } finally {
      submitting = false;
    }
  }

  function initForm() {
    // Python 模式下明确呈现“模拟导入 UOM 作业计划”定位，默认不勾选立即升空以演示飞前评估与到点排程
    const titleEl = el("planFormTitle");
    const subEl = el("planFormSub");
    const submitBtn = document.querySelector("#newPlanForm button[type=submit]");
    const launchChk = el("planLaunchNow");
    if (titleEl) titleEl.textContent = "模拟导入 UOM 作业计划";
    if (subEl) subEl.textContent = "外部审批状态作为输入字段记录；本系统仅执行飞前风险预判、错峰建议与排程监控，不代替空域审批";
    if (submitBtn) submitBtn.textContent = "模拟导入计划";
    if (launchChk) launchChk.checked = false;

    const fieldSel = el("planFieldSelect");
    if (fieldSel && !fieldSel.options.length) {
      const preferred = candidateFields.filter(f => f.category === "重点候选" || f.category === "条件关注");
      const list = preferred.length ? preferred : candidateFields;
      fieldSel.innerHTML = list
        .map(f => `<option value="${f.code}">${f.code} · ${f.name}（${f.category}）</option>`)
        .join("");
    }

    const sortBtn = el("btnTogglePlanSort");
    if (sortBtn) {
      sortBtn.addEventListener("click", () => {
        sortByPriority = !sortByPriority;
        sortBtn.textContent = sortByPriority ? "当前：按协调优先级排序" : "当前：按台账编号排序";
        const f = hooks.getLiveFrame?.();
        if (f) render(f);
      });
    }

    // 绑定改期弹窗提交
    const shiftDialog = el("shiftDialog");
    const shiftForm = el("shiftForm");
    el("shiftCancel").onclick = () => shiftDialog.close();
    shiftForm.addEventListener("submit", async e => {
      e.preventDefault();
      const frame = hooks.getLiveFrame?.();
      if (!frame) return;
      const planId = shiftDialog.dataset.plan;
      const current = frame.plans.find(p => p.planId === planId);
      const start = el("shiftFrom").value;
      const end = el("shiftTo").value;
      const entry = `${start}–${end}`;
      if (entry === shiftDialog.dataset.suggestion && entry !== `${current?.advice?.from}–${current?.advice?.to}`) {
        el("shiftError").textContent = "现场风况或占用条件已变化，请关闭弹窗重新打开查看最新建议。";
        return;
      }
      const res = await postPlanApi("request", { planId, start, end });
      if (res?.ok) {
        shiftDialog.close();
        showNotice(`已向 ${current?.shortCode || planId}（${current?.pilotName || ""}）发出错峰建议 ${entry}，等待飞手回执。`, false);
      } else {
        el("shiftError").textContent = "时段无效，或该飞手/地块在所选时段已被占用。";
      }
    });

    // 绑定模拟导入 UOM 作业计划表单
    el("newPlanForm").addEventListener("submit", async e => {
      e.preventDefault();
      const uavSel = el("planUavModel");
      const symbol = uavSel.selectedOptions[0]?.dataset.symbol || "sprayer";
      const launchNow = el("planLaunchNow").checked;
      const res = await postPlanApi("import", {
        fieldCode: el("planFieldSelect").value,
        pilotName: el("planPilotName").value.trim(),
        phone: el("planPilotPhone").value.trim(),
        uavModel: uavSel.value,
        symbol,
        timeWindow: el("planTimeWindow").value.trim(),
        windLimit: Number(el("planWindLimit").value),
        externalSource: el("planExternalSource")?.value || "UOM 平台同步",
        externalApproval: el("planExternalApproval")?.value || "UOM 已报备",
        launchNow
      });
      if (res?.ok) {
        if (res.launchedTargetId) {
          hooks.onFocusMonitorTarget?.(res.launchedTargetId);
        } else {
          showNotice(`已模拟导入作业计划 ${res.planId}，已纳入飞前风险评估与到点自动升空排程。`, false);
        }
      }
    });

    // 绑定表格与顶部优先协调条的操作按钮委托
    const handleActionClick = async e => {
      const btn = e.target.closest("button");
      const frame = hooks.getLiveFrame?.();
      if (!btn || !frame) return;

      const sbField = btn.getAttribute("data-plan-sandbox");
      if (sbField) {
        hooks.onJumpSandboxField?.(sbField);
        return;
      }
      if (frame.reviewMode) return;

      const focusId = btn.getAttribute("data-focus-live");
      if (focusId) {
        hooks.onFocusMonitorTarget?.(focusId);
        return;
      }
      if (btn.dataset.reply) {
        await postPlanApi("resolve", {
          planId: btn.dataset.reply,
          accepted: btn.dataset.accept === "yes"
        });
        return;
      }
      if (btn.dataset.launchPlan) {
        const res = await postPlanApi("launch", { planId: btn.dataset.launchPlan });
        if (res?.launchedTargetId) {
          hooks.onFocusMonitorTarget?.(res.launchedTargetId);
        }
        return;
      }
      if (btn.dataset.reschedPlan) {
        openShiftDialog(frame, btn.dataset.reschedPlan);
      }
    };

    el("plansTableBody").addEventListener("click", handleActionClick);
    el("planPriorityBanner")?.addEventListener("click", handleActionClick);

    // 绑定右侧事件归档：按 sec + revision 精准跳回实时监测回看快照
    el("archiveEventList").addEventListener("pointerdown", e => {
      if (e.button !== 0) return;
      const item = e.target.closest("[data-arch-sec]");
      if (!item) return;
      const sec = Number(item.getAttribute("data-arch-sec"));
      const tid = item.getAttribute("data-arch-target") || undefined;
      const revRaw = item.getAttribute("data-arch-rev");
      const rev = revRaw !== null && revRaw !== "" ? Number(revRaw) : undefined;
      hooks.onSeekArchiveEvent?.(sec, tid, rev);
    });
  }

  function openShiftDialog(frame, planId) {
    const plan = frame.plans.find(p => p.planId === planId);
    if (!plan) return;
    const shiftDialog = el("shiftDialog");
    const shiftForm = el("shiftForm");
    shiftForm.reset();
    shiftDialog.dataset.plan = plan.planId;
    el("shiftTitle").textContent = `${plan.shortCode} 铁路侧错峰建议 · 原报备时段 ${plan.timeWindow}`;
    el("shiftError").textContent = "仅记录铁路侧协调建议并等待飞手回执，不改动外部空域报备属性。";
    const tip = plan.advice || {};
    shiftDialog.dataset.suggestion = tip.from ? `${tip.from}–${tip.to}` : "";
    el("shiftAdvice").textContent = "飞前风况与冲突核查 · " + (tip.message || "待复核")
      + (tip.from ? `。推荐改至 ${tip.from}–${tip.to}（保留 ${tip.duration} 分钟，全时段模拟风速峰值 ${tip.peak} m/s，无雨，飞手与地块均空闲）。` : "")
      + " 采用模拟分时气象数据。";
    el("shiftFrom").value = tip.from || "";
    el("shiftTo").value = tip.to || "";
    shiftDialog.showModal();
  }

  function render(frame) {
    if (!frame) return;
    const submitBtn = document.querySelector("#newPlanForm button[type=submit]");
    if (submitBtn) submitBtn.disabled = Boolean(frame.reviewMode);

    const plans = frame.plans || [];
    const total = plans.length;
    const activeCnt = plans.filter(p => p.status.includes("作业中")).length;
    const urgentCnt = plans.filter(p => p.coordinationPriority?.level === "urgent" || p.status.includes("预警")).length;
    const reschedCnt = plans.filter(p => p.status.includes("已改期")).length;

    setHtmlIfChanged(el("planKpiRow"), `
      <div class="kpi-card"><span>今日接入 UOM / 登记计划</span><strong>${total} 项</strong></div>
      <div class="kpi-card"><span>当前在空作业</span><strong class="tone-normal">${activeCnt} 项</strong></div>
      <div class="kpi-card"><span>优先协调 / 强风预警</span><strong class="${urgentCnt > 0 ? "tone-warn" : ""}">${urgentCnt} 项</strong></div>
      <div class="kpi-card"><span>已确认错峰改期</span><strong class="tone-normal">${reschedCnt} 项</strong></div>
    `);

    el("planWindCompareHint").textContent =
      `当前走廊风速 ${frame.wind.speed.toFixed(1)} m/s（${frame.wind.bearingText}） · 综合 157 块田长期画像、分时风雨与资源占用排序`;

    // 顶部「今日飞前优先协调提醒」卡片：提取待协调的前 3 条高优待飞计划
    const waitingUrgent = [...plans]
      .filter(p => !p.linkedTargetId && ["urgent", "attention"].includes(p.coordinationPriority?.level))
      .sort((a, b) => (b.coordinationPriority?.score || 0) - (a.coordinationPriority?.score || 0))
      .slice(0, 3);

    const prioBanner = el("planPriorityBanner");
    if (prioBanner) {
      prioBanner.hidden = waitingUrgent.length === 0;
      if (waitingUrgent.length > 0) {
        const itemsHtml = waitingUrgent.map(p => {
          const cp = p.coordinationPriority;
          const badgeCls = cp.level === "urgent" ? "tone-high" : "tone-warn";
          const quickBtn = p.pendingWindow
            ? `<button type="button" class="btn-primary btn-xs" data-reply="${p.planId}" data-accept="yes">模拟飞手确认</button>`
            : `<button type="button" class="btn-warn btn-xs" data-resched-plan="${p.planId}">${p.advice?.from ? `建议改至 ${p.advice.from}` : "协调改期"}</button>`;
          return `
            <div class="plan-prio-item">
              <div class="plan-prio-main">
                <span class="risk-pill ${badgeCls}">${cp.label}</span>
                <strong>${p.shortCode} · ${p.pilotName}（${p.fieldCode} ${p.fieldName} · ${p.timeWindow}）</strong>
                <span class="plan-prio-reason">${cp.reason}</span>
              </div>
              <div class="plan-prio-actions">
                ${frame.reviewMode ? "" : quickBtn}
                <button type="button" class="btn-subtle btn-xs" data-plan-sandbox="${p.fieldCode}">沙盘预演</button>
              </div>
            </div>
          `;
        }).join("");
        setHtmlIfChanged(prioBanner, `
          <div class="plan-prio-head"><strong>今日飞前优先协调清单（先联系谁）</strong><span class="muted-hint">结合田块临轨排名、机型抗风上限与距开飞时长自动排序</span></div>
          ${itemsHtml}
        `);
      }
    }

    // 台账列表（支持按协调优先级排序或按编号排序）
    const orderedPlans = sortByPriority
      ? [...plans].sort((a, b) => (b.coordinationPriority?.score || 0) - (a.coordinationPriority?.score || 0))
      : plans;

    const nowHHMM = frame.clock.slice(0, 5);
    const rowsHtml = orderedPlans.map(p => {
      const statusTone = p.status.includes("预警") ? "tone-warn"
        : ["作业中", "已改期"].includes(p.status) ? "tone-normal" : "";
      const bounds = p.timeWindow.match(/^(\d\d:\d\d)[–-](\d\d:\d\d)$/);
      const outside = p.linkedTargetId && bounds && (nowHHMM < bounds[1] || nowHHMM >= bounds[2]);
      const fp = p.fieldProfileMeta;
      const fieldRankSub = fp?.rank
        ? `<div class="muted-hint">临轨画像第 ${fp.rank}/${fp.evaluatedTotal} 块 · 距轨 ${fp.routeTrackDist}m</div>`
        : (fp?.routeTrackDist ? `<div class="muted-hint">航线距轨 ${fp.routeTrackDist}m</div>` : "");

      const extApp = p.externalApproval || "UOM 已报备";
      const extTone = extApp.includes("已报备") ? "ext-tag-ok" : "ext-tag-unk";
      const prio = p.coordinationPriority;
      const prioTag = prio && !p.linkedTargetId && prio.level !== "done"
        ? `<span class="plan-mini-prio is-${prio.level}">${prio.label}</span>`
        : "";

      let actionBtns = "";
      const sbBtn = `<button type="button" class="btn-subtle btn-xs" data-plan-sandbox="${p.fieldCode}" title="载入推演沙盘查看田块画像与60秒轨迹">沙盘预演</button>`;
      if (frame.reviewMode) {
        actionBtns = `<span class="muted-hint">历史回看</span> ${sbBtn}`;
      } else if (p.linkedTargetId) {
        actionBtns = `<button type="button" class="btn-subtle btn-xs" data-focus-live="${p.linkedTargetId}">定位在飞 (${p.linkedTargetId})</button> ${sbBtn}`;
      } else if (p.pendingWindow) {
        actionBtns = `<button type="button" class="btn-primary btn-xs" data-reply="${p.planId}" data-accept="yes">模拟确认</button>
          <button type="button" class="btn-subtle btn-xs" data-reply="${p.planId}" data-accept="no">模拟拒绝</button> ${sbBtn}`;
      } else if (p.status.startsWith("待飞") || p.status === "已改期") {
        const reschedLabel = p.advice?.from
          ? `建议 ${p.advice.from}–${p.advice.to}`
          : (p.advice?.original?.reasons?.length ? "需人工协调" : "调整时段");
        const reschedBtn = p.status.startsWith("待飞")
          ? `<button type="button" class="btn-warn btn-xs" data-resched-plan="${p.planId}">${reschedLabel}</button>`
          : "";
        const launchBtn = `<button type="button" class="btn-subtle btn-xs" data-launch-plan="${p.planId}" title="不等待计划时刻，立即模拟起飞进入实时监测">模拟升空</button>`;
        actionBtns = `${reschedBtn} ${launchBtn} ${sbBtn}`;
      } else {
        actionBtns = sbBtn;
      }

      return `
        <tr>
          <td><strong>${p.shortCode}</strong>${prioTag ? `<div style="margin-top:3px;">${prioTag}</div>` : ""}</td>
          <td>${p.fieldCode} · ${p.fieldName}${fieldRankSub}</td>
          <td>${p.pilotName}<br/><span class="muted-hint">${p.phone || "—"}</span></td>
          <td>${p.uavModel || "T25 农业植保机"}<br/><span class="muted-hint">${p.windLimit == null ? "—" : "抗风上限 " + Number(p.windLimit).toFixed(1) + " m/s"}</span></td>
          <td>
            <div>${p.timeWindow}</div>
            <span class="plan-ext-badge ${extTone}" title="外部来源：${p.externalSource || 'UOM'}（铁路侧不越权审批）">${p.externalSource || "UOM"} · ${extApp}</span>
          </td>
          <td>
            <span class="risk-pill ${statusTone}">${p.status}</span>
            ${p.shiftWarning ? `<small class="pending-shift">人工时段待复核 · ${p.shiftWarning}</small>` : ""}
            ${outside ? `<small class="pending-shift">计划时段外运行</small>` : ""}
            ${p.pendingWindow ? `<small class="pending-shift">待飞手回执 · 建议 ${p.pendingWindow}</small>` : ""}
            ${p.declinedReschedule && !p.pendingWindow ? `<small class="pending-shift">飞手婉拒改期 · 飞前重点盯防</small>` : ""}
          </td>
          <td><div class="plan-act-group">${actionBtns}</div></td>
        </tr>
      `;
    }).join("");
    setHtmlIfChanged(el("plansTableBody"), rowsHtml);

    // 右侧全量监测、驱离与计划协调事件归档（点击按 sec + revision 跳回现场历史回看）
    const evList = frame.archiveEvents || frame.events || [];
    const archHtml = evList.map(ev => `
      <div class="event-item" data-arch-sec="${ev.sec}" data-arch-rev="${ev.revision ?? ""}" data-arch-target="${ev.targetId || ""}">
        <div class="event-top">
          <span>${ev.title}</span>
          <span class="event-clock">${ev.clock}</span>
        </div>
        <div class="event-detail">${ev.detail || ""}</div>
      </div>
    `).join("");
    setHtmlIfChanged(el("archiveEventList"), archHtml || `<div class="muted-hint" style="padding:8px;">暂无历史事件记录</div>`);
  }

  initForm();

  return {
    render
  };
};
