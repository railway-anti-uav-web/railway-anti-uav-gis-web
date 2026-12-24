// TokSim 联调前端交互控制器（阶段 3.4 与 4.2）：
// 负责在实时监测右侧面板提供「转入 TokSim」入口、后台作业状态轮询、多方案对照表、
// 实时时钟倒计时扣除、过期提示横幅（「原条件已变化，需重新推演」）及地图三线区分叠加。
window.createTokSimBridgeUI = function createTokSimBridgeUI({ getLiveFrame, corridorMap }) {
  const el = id => document.getElementById(id);

  const btnSend = el("btnSendToTokSim");
  const card = el("toksimJobCard");
  const statusPill = el("toksimStatusPill");
  const btnRerun = el("btnRerunTokSim");
  const btnCancel = el("btnCancelTokSim");
  const btnClose = el("btnCloseTokSimCard");
  const chkWindAlt = el("chkTokSimWindAlt");
  const chkPilotAlt = el("chkTokSimPilotAlt");
  const expireBanner = el("toksimExpireBanner");
  const errorBox = el("toksimErrorBox");
  const metaLine = el("toksimMetaLine");
  const compareWrap = el("toksimCompareWrap");
  const compareTbody = el("toksimCompareTbody");
  const legendBar = el("toksimLegendBar");
  const chkOverlay = el("chkShowTokSimOverlay");

  if (!btnSend || !card) return { syncTarget() {} };

  let currentJobId = null;
  let lastJobData = null;
  let pollTimer = null;
  let focusedOnce = false;

  // Python 后端模式下展示「转入 TokSim」入口按钮
  btnSend.hidden = false;

  function stopPolling() {
    if (pollTimer) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  // 根据勾选的对照条件组装提交给 /api/v1/toksim/jobs 的多方案清单
  function buildSelectedSchemes() {
    const schemes = [{ schemeName: "baseline" }];
    if (chkWindAlt?.checked) {
      schemes.push({ schemeName: "wind_25", windBearing: 25 });
    }
    if (chkPilotAlt?.checked) {
      schemes.push({ schemeName: "pilot_ack", focusNoticeSent: true, focusPilotAcked: true });
    }
    return schemes;
  }

  // 根据当前作业状态在二维走廊地图上叠加或清除 TokSim 基线/方案预测航迹
  function syncMapOverlay(job) {
    if (!corridorMap?.showTokSimOverlay) return;
    if (!job || card.hidden || !chkOverlay?.checked) {
      corridorMap.showTokSimOverlay(null);
      return;
    }
    const baseScheme = (job.schemes || []).find(s => s.schemeName === "baseline") || (job.schemes || [])[0];
    const altScheme = (job.schemes || []).find(s => s.schemeName !== baseScheme?.schemeName && s.result?.trailLL?.length > 1);
    const baseTrail = baseScheme?.result?.trailLL || null;
    const altTrail = altScheme?.result?.trailLL || null;
    if (!baseTrail && !altTrail) {
      corridorMap.showTokSimOverlay(null);
      return;
    }
    corridorMap.showTokSimOverlay({ baselineTrailLL: baseTrail, schemeTrailLL: altTrail }, !focusedOnce);
    focusedOnce = true;
  }

  // 格式化入 100m / 30m 预计时间（按实时监测已走过秒数扣减剩余倒计时）
  function formatTtcCell(scheme, freshness) {
    const m = scheme.result?.metrics;
    if (!m) return "—";
    const elapsed = Number(freshness?.elapsedSec || 0);
    const fmt = (rawVal) => {
      if (rawVal === null || rawVal === undefined) return "未入";
      const rem = Math.max(0, Number(rawVal) - elapsed);
      return elapsed > Number(rawVal) ? `${Number(rawVal).toFixed(0)}s(已过)` : `${rem.toFixed(0)}s`;
    };
    return `${fmt(m.ttc100Sec)} / ${fmt(m.ttc30Sec)}`;
  }

  function renderJob(job) {
    lastJobData = job;
    card.hidden = false;

    const running = !["completed", "failed", "cancelled"].includes(job.status);
    statusPill.textContent = job.statusLabel || job.status;
    statusPill.className = "toksim-status-pill is-" + (job.status || "queued");
    btnCancel.hidden = !running;
    btnRerun.disabled = running;

    // 1. 失败原因显式提示（绝不影响监测页继续运行）
    if (job.error) {
      errorBox.hidden = false;
      errorBox.textContent = "推演提示：" + job.error;
    } else {
      errorBox.hidden = true;
    }

    // 2. 过期判定横幅（保留旧结果，但阻止误把过期结论当当前依据）
    const fresh = job.freshness;
    if (fresh?.expired) {
      expireBanner.hidden = false;
      const reasonStr = (fresh.reasons || []).join("；");
      expireBanner.innerHTML =
        `<strong>${escapeHtml(fresh.bannerText || "原条件已变化，需重新推演")}</strong>` +
        (reasonStr ? `<span>（${escapeHtml(reasonStr)}）</span>` : "");
    } else {
      expireBanner.hidden = true;
    }

    // 3. 快照溯源、已走过秒数、各步耗时与三方核对状态摘要
    const first = (job.schemes || [])[0] || {};
    const t = first.timings || {};
    const timingParts = [];
    if (t.uploadSec != null) timingParts.push(`上传 ${t.uploadSec}s`);
    if (t.createSec != null) timingParts.push(`建任务 ${t.createSec}s`);
    if (t.runSec != null) timingParts.push(`推演 ${t.runSec}s`);
    if (t.collectSec != null) timingParts.push(`回传 ${t.collectSec}s`);
    const diffTag = first.diffPassed === true
      ? "三方核对 0 差异"
      : first.diffPassed === false
        ? `三方核对 ${first.diffCount} 处差异`
        : "";
    const elapsedTag = fresh ? `已走过 +${fresh.elapsedSec}s` : "";
    metaLine.textContent = [
      `快照 ${job.snapshotId}`,
      `起点 ${job.sourceClock}`,
      `目标 ${job.focusTargetId}#${job.focusFlightId ?? ""}`,
      elapsedTag,
      diffTag,
      timingParts.join(" · ")
    ].filter(Boolean).join(" · ");

    // 4. 多方案对照表与「在 TokSim 中查看回放」链接
    const rows = job.schemes || [];
    const hasResultOrLink = rows.some(s => s.result || s.replayUrl);
    compareWrap.hidden = !hasResultOrLink;
    legendBar.hidden = !rows.some(s => s.result?.trailLL?.length > 1);
    if (hasResultOrLink) {
      const cmpMap = new Map((job.compare?.rows || []).map(r => [r.schemeName, r]));
      const schemeNames = { baseline: "基线", wind_25: "改风向 25°", pilot_ack: "飞手回执" };
      compareTbody.innerHTML = rows.map(s => {
        const cmp = cmpMap.get(s.schemeName);
        const m = s.result?.metrics;
        const label = schemeNames[s.schemeName] || s.schemeName;
        const riskText = m?.riskLevel || (s.status === "failed" ? "失败" : s.statusLabel || "—");
        const distText = m?.minDistMeters != null
          ? `${m.minDistMeters.toFixed(1)}m` +
            (cmp?.deltaMinDistMeters != null && !cmp.isBaseline
              ? ` (${cmp.deltaMinDistMeters >= 0 ? "+" : ""}${cmp.deltaMinDistMeters.toFixed(0)})`
              : "")
          : "—";
        const divText = cmp?.isBaseline
          ? "基准"
          : cmp?.firstDivergenceSec != null
            ? `+${cmp.firstDivergenceSec}s`
            : "—";
        const linkHtml = s.replayUrl
          ? `<a class="toksim-replay-link" href="${escapeHtml(s.replayUrl)}" target="_blank" rel="noopener">查看 ↗</a>`
          : "—";
        return `
          <tr>
            <td><strong>${escapeHtml(label)}</strong></td>
            <td>${escapeHtml(riskText)}</td>
            <td>${escapeHtml(distText)}</td>
            <td>${escapeHtml(formatTtcCell(s, s.result?.freshness || fresh))}</td>
            <td>${escapeHtml(divText)}</td>
            <td>${linkHtml}</td>
          </tr>
        `;
      }).join("");
    }
    syncMapOverlay(job);
  }

  async function pollCurrentJob() {
    if (!currentJobId || card.hidden) return;
    try {
      const resp = await fetch(`/api/v1/toksim/jobs/${encodeURIComponent(currentJobId)}`, { cache: "no-store" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const job = await resp.json();
      renderJob(job);
      // 运行中高频 1.2s 轮询；完成后低频 2.5s 刷新实时倒计时扣除与过期横幅
      const nextMs = ["completed", "failed", "cancelled"].includes(job.status) ? 2500 : 1200;
      pollTimer = setTimeout(pollCurrentJob, nextMs);
    } catch (err) {
      errorBox.hidden = false;
      errorBox.textContent = "查询 TokSim 作业进度失败：" + (err?.message || err);
      pollTimer = setTimeout(pollCurrentJob, 3000);
    }
  }

  async function submitJob() {
    const frame = getLiveFrame?.();
    const targetId = frame?.selectedTargetId || frame?.targets?.[0]?.id || null;
    if (!targetId) {
      card.hidden = false;
      errorBox.hidden = false;
      errorBox.textContent = "当前没有在空目标，无法抓取快照发起 TokSim 推演。";
      return;
    }
    stopPolling();
    focusedOnce = false;
    card.hidden = false;
    errorBox.hidden = true;
    expireBanner.hidden = true;
    statusPill.textContent = "提交中";
    statusPill.className = "toksim-status-pill is-exporting";
    metaLine.textContent = `正在抓拍目标 ${targetId} 的全场快照并提交 TokSim...`;

    try {
      const resp = await fetch("/api/v1/toksim/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          focusTargetId: targetId,
          durationSec: 120,
          schemes: buildSelectedSchemes()
        })
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(body.detail || `提交失败 (HTTP ${resp.status})`);
      }
      currentJobId = body.jobId;
      renderJob(body);
      pollTimer = setTimeout(pollCurrentJob, 1000);
    } catch (err) {
      statusPill.textContent = "失败";
      statusPill.className = "toksim-status-pill is-failed";
      errorBox.hidden = false;
      errorBox.textContent = "提交 TokSim 推演失败：" + (err?.message || err);
    }
  }

  async function cancelJob() {
    if (!currentJobId) return;
    btnCancel.disabled = true;
    try {
      const resp = await fetch(`/api/v1/toksim/jobs/${encodeURIComponent(currentJobId)}/cancel`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cleanupRemote: true })
      });
      if (resp.ok) {
        const job = await resp.json();
        stopPolling();
        renderJob(job);
      }
    } finally {
      btnCancel.disabled = false;
    }
  }

  btnSend.addEventListener("click", submitJob);
  btnRerun?.addEventListener("click", submitJob);
  btnCancel?.addEventListener("click", cancelJob);
  btnClose?.addEventListener("click", () => {
    stopPolling();
    card.hidden = true;
    corridorMap?.showTokSimOverlay?.(null);
  });
  chkOverlay?.addEventListener("change", () => syncMapOverlay(lastJobData));

  return {
    syncTarget(frame, target) {
      btnSend.disabled = Boolean(!target || frame?.reviewMode);
    }
  };
};
