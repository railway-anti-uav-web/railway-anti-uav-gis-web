// 前端主控制器：连接连续实时世界内核（createRealtimeWorld）与「实时监测」「推演沙盘」「作业计划」「三维场景」工作区。
// 核心职责：
// 1. 驱动 requestAnimationFrame 连续物理时钟（后台持续运行，切换至沙盘或计划页时实时监测不中断）；
// 2. 同步刷新「实时监测」全局走廊地图、左下 250 m 局部预测窗、右侧在空队列、60s 距轨趋势曲线、四步核销条及事件流；
// 3. 管理底部可折叠「场景与外部状态输入」栏（场景切换、实时改风、地图点击投放目标、列车加开/延后、信号中断与飞手反馈）；
// 4. 驱动「推演沙盘」快照克隆与 157 处候选田块独立 A/B 变量反事实推演；
// 5. 驱动「作业计划」报备台账、飞前改期确认、新计划升空联动与历史快照回看。
(function bootstrapApp() {
  const geo = window.RAILWAY_GEO;
  const physics = window.PhysicsEngine;
  const candidateFields = window.CANDIDATE_FIELDS || [];

  // 1. 启动无限连续实时监测世界
  // 后端入口不实例化网页时钟，即使后端离线也不会偷偷换回本地演练。
  const backendMode = location.protocol !== "file:" && location.pathname === "/monitor";
  const world = backendMode ? window.createMonitorReader() : window.createRealtimeWorld({
    geo,
    engine: physics,
    candidateFields
  });
  // 暴露只读调试句柄便于浏览器自动化核验
  window.__RAILWAY_WORLD__ = world;

  // 三维场景只读订阅当前帧（兼容 Python 后端模式与本地离线 JS 模式），第一次打开该页时才加载 Cesium
  const scene3dView = window.createScene3dView({
    containerId: "cesiumContainer",
    statusId: "scene3dStatus",
    readoutId: "scene3dReadout",
    onSelectTarget(targetId) {
      world.selectTarget(targetId);
    },
    getFrame() {
      return world.getViewFrame();
    }
  });

  // 当前激活主工作区：monitor | sandbox | plans | scene3d（Python 后端模式四大工作区已全面打通）
  let activePage = "monitor";
  let mapSpawnArmed = false;
  let coordPickArmed = false;
  let sandboxReader = null;
  let plansReader = null;
  let toksimBridgeUI = null;
  let activeTrial = null, displayedTrial = null, lastTrial = null;

  // 2. 初始化走廊全局 GIS 地图与左下联动 250 m 局部预测窗
  const corridorMap = window.createCorridorMap({
    readOnly: backendMode, initialTiles: "online",
    onSelectTarget(targetId) {
      world.selectTarget(targetId);
    },
    onMapSpawnClick(coord) {
      const category = document.getElementById("selectSpawnCategory").value;
      const intent = document.getElementById("selectSpawnIntent").value;
      world.spawnExternalTarget({
        coord,
        category,
        intent,
        registered: false
      });
      setMapSpawnArmed(false);
    },
    onCoordPicked({ coord, xy }) {
      const out = document.getElementById("coordPickOutput");
      const text = `纬度 ${coord[0]}, 经度 ${coord[1]}  |  平面 X=${xy.x}m, Y=${xy.y}m`;
      out.textContent = text;
      navigator.clipboard?.writeText(`[${coord[0]}, ${coord[1]}]`).catch(() => {});
    },
    onJumpSandboxField(fieldCode) {
      if (backendMode) {
        switchPage("sandbox");
        sandboxReader?.openWithField(fieldCode);
        return;
      }
      loadCandidateFieldIntoSandbox(fieldCode);
      switchPage("sandbox");
    },
    onTileStatus(statusText) {
      const el = document.getElementById("tileSourceStatus");
      if (el) el.textContent = statusText;
    }
  });

  const closeupView = window.CloseupGraphics.createCloseupView(document.getElementById("closeupCanvas"));
  const distanceTrendCanvas = document.getElementById("distanceTrendCanvas");

  // 局部预测窗相机按钮状态同步
  const btnCloseupOverview = document.getElementById("btnCloseupOverview");
  const btnCloseupFollow = document.getElementById("btnCloseupFollow");
  const btnCloseupExpand = document.getElementById("btnCloseupExpand");
  const closeupCard = document.getElementById("closeupCard");

  function syncCloseupModeButtons(mode) {
    btnCloseupOverview.classList.toggle("is-active", mode === "overview");
    btnCloseupFollow.classList.toggle("is-active", mode === "follow");
  }
  closeupView.onModeChange(syncCloseupModeButtons);

  btnCloseupOverview.addEventListener("click", () => {
    closeupView.setCameraMode("overview");
    syncCloseupModeButtons("overview");
  });
  btnCloseupFollow.addEventListener("click", () => {
    closeupView.setCameraMode("follow");
    syncCloseupModeButtons("follow");
  });
  btnCloseupExpand.addEventListener("click", () => {
    const expanded = closeupCard.classList.toggle("is-expanded");
    btnCloseupExpand.textContent = expanded ? "还原" : "放大";
    requestAnimationFrame(() => closeupView.render(world.getViewFrame()));
  });

  // 3. 顶部主工作区导航切换（实时监测、推演沙盘、作业计划三大工作区共享同一时钟与数据流）
  function switchPage(pageKey) {
    activePage = pageKey;
    document.querySelectorAll(".nav-tab").forEach(btn => {
      btn.classList.toggle("is-active", btn.dataset.page === pageKey);
    });
    document.getElementById("pageMonitor").hidden = pageKey !== "monitor";
    document.getElementById("pageSandbox").hidden = pageKey !== "sandbox";
    document.getElementById("pagePlans").hidden = pageKey !== "plans";
    document.getElementById("pageScene3d").hidden = pageKey !== "scene3d";

    if (pageKey === "monitor") {
      requestAnimationFrame(() => {
        corridorMap.map.invalidateSize({ animate: false });
        renderMonitorWorkspace(world.getViewFrame());
      });
    } else if (pageKey === "sandbox") {
      if (backendMode) {
        requestAnimationFrame(() => sandboxReader?.onEnterPage());
      } else {
        requestAnimationFrame(() => runSandboxSimulation());
      }
    } else if (pageKey === "plans") {
      if (backendMode) {
        plansReader?.render(world.getViewFrame());
      } else {
        renderPlansWorkspace(world.getViewFrame());
      }
    } else if (pageKey === "scene3d") {
      scene3dView.open(world.getViewFrame());
    }
  }

  document.querySelectorAll(".nav-tab").forEach(btn => {
    btn.addEventListener("click", () => switchPage(btn.dataset.page));
  });

  // 4. 顶栏时钟、暂停/继续、倍速、图层菜单与地图维护交互
  document.getElementById("btnPlayPause").addEventListener("click", () => {
    if (backendMode) return world.togglePaused();
    if (world.getViewFrame().reviewMode) {
      world.exitReviewToLive();
      world.setPaused(false);
    } else {
      world.togglePaused();
    }
  });

  document.querySelectorAll(".speed-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const mult = Number(btn.dataset.speed) || 1;
      world.setSpeedMultiplier(mult);
      document.querySelectorAll(".speed-btn").forEach(b => b.classList.toggle("is-active", b === btn));
    });
  });

  const btnLayerMenu = document.getElementById("btnLayerMenu");
  const layerPopover = document.getElementById("layerPopover");
  const btnPanelMenu = document.getElementById("btnPanelMenu");
  const panelPopover = document.getElementById("panelPopover");
  const btnRestoreCloseup = document.getElementById("btnRestoreCloseup");
  const btnRestoreMonitorSide = document.getElementById("btnRestoreMonitorSide");
  const btnToggleScene3dSide = document.getElementById("btnToggleScene3dSide");
  const btnFloatingExpandAll = document.getElementById("btnFloatingExpandAll");

  // 界面各区域面板显隐状态（支持勾选单项收起或一键全部收起进入纯净大屏视野）
  const panelVisibility = {
    hud: true,
    closeup: true,
    drawer: true,
    right: true,
    sandbox: true
  };

  function refreshActiveStageSize() {
    requestAnimationFrame(() => {
      const frame = world.getViewFrame();
      if (activePage === "monitor") {
        corridorMap.map.invalidateSize({ animate: false });
        if (frame && panelVisibility.closeup) closeupView.render(frame);
      } else if (activePage === "scene3d") {
        scene3dView.resize?.();
      } else if (activePage === "sandbox") {
        if (backendMode) sandboxReader?.redraw?.();
        else if (typeof runSandboxSimulation === "function") runSandboxSimulation();
      }
    });
  }

  function applyPanelVisibility() {
    const keys = Object.keys(panelVisibility);
    let hiddenCount = 0;
    for (const key of keys) {
      const visible = Boolean(panelVisibility[key]);
      if (!visible) hiddenCount += 1;
      document.body.classList.toggle(`hide-panel-${key}`, !visible);
      const chk = panelPopover?.querySelector(`input[data-panel="${key}"]`);
      if (chk) chk.checked = visible;
    }
    const allHidden = hiddenCount === keys.length;
    if (btnPanelMenu) {
      btnPanelMenu.classList.toggle("has-collapsed", hiddenCount > 0);
      btnPanelMenu.textContent = allHidden ? "面板 · 已全收起" : hiddenCount > 0 ? `面板 · 已收起${hiddenCount}` : "面板";
    }
    if (btnRestoreCloseup) btnRestoreCloseup.hidden = panelVisibility.closeup || allHidden;
    if (btnRestoreMonitorSide) btnRestoreMonitorSide.hidden = panelVisibility.right || allHidden;
    if (btnToggleScene3dSide) btnToggleScene3dSide.textContent = panelVisibility.right ? "收起侧栏" : "展开侧栏";
    if (btnFloatingExpandAll) btnFloatingExpandAll.hidden = !allHidden;
    refreshActiveStageSize();
  }

  function setAllPanelsVisible(visible) {
    for (const key of Object.keys(panelVisibility)) {
      panelVisibility[key] = visible;
    }
    if (visible && closeupCard.classList.contains("is-expanded")) {
      closeupCard.classList.remove("is-expanded");
      btnCloseupExpand.textContent = "放大";
    }
    applyPanelVisibility();
  }

  btnLayerMenu.addEventListener("click", e => {
    e.stopPropagation();
    if (panelPopover && !panelPopover.hidden) {
      panelPopover.hidden = true;
      btnPanelMenu?.setAttribute("aria-expanded", "false");
    }
    const willOpen = layerPopover.hidden;
    layerPopover.hidden = !willOpen;
    btnLayerMenu.setAttribute("aria-expanded", String(willOpen));
  });

  btnPanelMenu?.addEventListener("click", e => {
    e.stopPropagation();
    if (!layerPopover.hidden) {
      layerPopover.hidden = true;
      btnLayerMenu.setAttribute("aria-expanded", "false");
    }
    const willOpen = panelPopover.hidden;
    panelPopover.hidden = !willOpen;
    btnPanelMenu.setAttribute("aria-expanded", String(willOpen));
  });

  document.addEventListener("click", e => {
    if (!layerPopover.hidden && !layerPopover.contains(e.target) && e.target !== btnLayerMenu) {
      layerPopover.hidden = true;
      btnLayerMenu.setAttribute("aria-expanded", "false");
    }
    if (panelPopover && !panelPopover.hidden && !panelPopover.contains(e.target) && e.target !== btnPanelMenu) {
      panelPopover.hidden = true;
      btnPanelMenu?.setAttribute("aria-expanded", "false");
    }
  });

  panelPopover?.querySelectorAll("input[data-panel]").forEach(chk => {
    chk.addEventListener("change", () => {
      panelVisibility[chk.dataset.panel] = chk.checked;
      applyPanelVisibility();
    });
  });
  document.getElementById("btnCollapseAllPanels")?.addEventListener("click", () => {
    setAllPanelsVisible(false);
    panelPopover.hidden = true;
    btnPanelMenu?.setAttribute("aria-expanded", "false");
  });
  document.getElementById("btnExpandAllPanels")?.addEventListener("click", () => {
    setAllPanelsVisible(true);
    panelPopover.hidden = true;
    btnPanelMenu?.setAttribute("aria-expanded", "false");
  });
  btnFloatingExpandAll?.addEventListener("click", () => setAllPanelsVisible(true));
  document.getElementById("btnCloseupCollapse")?.addEventListener("click", () => {
    if (closeupCard.classList.contains("is-expanded")) {
      closeupCard.classList.remove("is-expanded");
      btnCloseupExpand.textContent = "放大";
    }
    panelVisibility.closeup = false;
    applyPanelVisibility();
  });
  btnRestoreCloseup?.addEventListener("click", () => {
    panelVisibility.closeup = true;
    applyPanelVisibility();
  });
  btnRestoreMonitorSide?.addEventListener("click", () => {
    panelVisibility.right = true;
    applyPanelVisibility();
  });
  btnToggleScene3dSide?.addEventListener("click", () => {
    panelVisibility.right = !panelVisibility.right;
    applyPanelVisibility();
  });
  document.querySelectorAll("[data-collapse-panel]").forEach(btn => {
    btn.addEventListener("click", () => {
      const key = btn.getAttribute("data-collapse-panel");
      if (key in panelVisibility) {
        panelVisibility[key] = false;
        applyPanelVisibility();
      }
    });
  });

  layerPopover.querySelectorAll("input[data-layer]").forEach(chk => {
    chk.addEventListener("change", () => {
      corridorMap.setLayerVisible(chk.dataset.layer, chk.checked);
    });
  });
  layerPopover.querySelectorAll('input[name="baseTileMode"]').forEach(rad => {
    rad.addEventListener("change", () => {
      if (rad.checked) corridorMap.setBaseTileMode(rad.value);
    });
  });

  document.getElementById("btnResetCorridorView").addEventListener("click", () => {
    corridorMap.resetCorridorView();
  });

  // 地图维护弹窗与坐标拾取
  const maintModal = document.getElementById("maintModal");
  const btnToggleCoordPick = document.getElementById("btnToggleCoordPick");
  document.getElementById("btnMapMaint").addEventListener("click", () => {
    maintModal.hidden = false;
  });
  document.getElementById("btnCloseMaint").addEventListener("click", () => {
    maintModal.hidden = true;
  });
  document.getElementById("btnFitCorridorMaint").addEventListener("click", () => {
    corridorMap.resetCorridorView();
    maintModal.hidden = true;
  });
  btnToggleCoordPick.addEventListener("click", () => {
    coordPickArmed = !coordPickArmed;
    if (coordPickArmed) setMapSpawnArmed(false);
    corridorMap.setInteractionMode(coordPickArmed ? "pick_coord" : "normal");
    btnToggleCoordPick.textContent = coordPickArmed ? "关闭地图坐标拾取" : "开启地图坐标拾取";
    if (coordPickArmed) {
      switchPage("monitor");
      maintModal.hidden = true;
    }
  });

  // 5. 底部可折叠「场景与外部状态输入」抽屉交互
  const drawerBody = document.getElementById("drawerBody");
  const btnToggleDrawer = document.getElementById("btnToggleDrawer");
  const drawerChevron = document.getElementById("drawerChevron");

  function setDrawerExpanded(expanded) {
    drawerBody.hidden = !expanded;
    btnToggleDrawer.setAttribute("aria-expanded", String(expanded));
    drawerChevron.textContent = expanded ? "▾ 收起" : "▴ 展开";
  }

  btnToggleDrawer.addEventListener("click", () => setDrawerExpanded(drawerBody.hidden));
  document.getElementById("topWindChip").addEventListener("click", () => {
    if (activePage !== "monitor") switchPage("monitor");
    if (!panelVisibility.drawer) {
      panelVisibility.drawer = true;
      applyPanelVisibility();
    }
    setDrawerExpanded(true);
  });

  // 场景切换按钮
  document.querySelectorAll("#scenarioButtons [data-scenario]").forEach(btn => {
    btn.addEventListener("click", () => {
      const key = btn.dataset.scenario;
      world.loadScenario(key);
    });
  });

  document.getElementById("chkAutoPilotResp").addEventListener("change", e => {
    world.setAutoPilotResponse(e.target.checked);
  });
  document.getElementById("chkAutoEscalate").addEventListener("change", e => {
    world.setAutoEscalate(e.target.checked);
  });

  // 实时风速、风吹向滑块与快捷预设按钮
  // 自动输入默认关闭。手动调风后，用户设置持续有效。
  for (const id of ["autoWeather","autoArrivals"]) {
    document.getElementById(id).onchange=e=>world.setAutomation(id,e.target.checked);
  }
  document.getElementById("forecastDetail").ontoggle=e=>{
    if(e.target.open) renderMonitorWorkspace(world.getViewFrame());
  };
  const inputWindSpeed = document.getElementById("inputWindSpeed");
  const inputWindBearing = document.getElementById("inputWindBearing");
  let isDraggingWind = false;
  let windEditHoldUntil = 0;
  let windInputTimer = null;

  function pushWindFromSliders() {
    clearTimeout(windInputTimer);
    windEditHoldUntil = performance.now() + 1200;
    world.setWind({
      speed: Number(inputWindSpeed.value),
      bearing: Number(inputWindBearing.value),
      source: "外部气象风场实时变更"
    });
  }
  for (const el of [inputWindSpeed, inputWindBearing]) {
    el.addEventListener("pointerdown", () => {
      isDraggingWind = true;
    });
    el.addEventListener("change", () => {
      isDraggingWind = false;
      pushWindFromSliders();
    });
  }
  window.addEventListener("pointerup", () => {
    if (isDraggingWind) {
      isDraggingWind = false;
      windEditHoldUntil = performance.now() + 1200;
    }
  });
  inputWindSpeed.addEventListener("input", () => {
    windEditHoldUntil = performance.now() + 1200;
    document.getElementById("valWindSpeed").textContent = `${Number(inputWindSpeed.value).toFixed(1)} m/s`;
    clearTimeout(windInputTimer);
    windInputTimer = setTimeout(pushWindFromSliders, 120);
  });
  inputWindBearing.addEventListener("input", () => {
    windEditHoldUntil = performance.now() + 1200;
    document.getElementById("valWindBearing").textContent = `${inputWindBearing.value}°`;
    clearTimeout(windInputTimer);
    windInputTimer = setTimeout(pushWindFromSliders, 120);
  });

  document.querySelectorAll("[data-wind-preset]").forEach(btn => {
    btn.addEventListener("click", () => {
      const [spd, brg] = btn.dataset.windPreset.split(",").map(Number);
      world.setWind({ speed: spd, bearing: brg, source: "外部气象风场实时变更" });
    });
  });

  // 地图点击动态投放目标模式开关
  function setMapSpawnArmed(armed) {
    mapSpawnArmed = armed;
    if (armed) {
      coordPickArmed = false;
      btnToggleCoordPick.textContent = "开启地图坐标拾取";
    }
    corridorMap.setInteractionMode(armed ? "spawn_target" : "normal");
    document.getElementById("spawnHintBanner").hidden = !armed;
  }

  document.getElementById("btnQuickSpawnMap").addEventListener("click", () => setMapSpawnArmed(!mapSpawnArmed));
  document.getElementById("btnArmMapSpawn").addEventListener("click", () => setMapSpawnArmed(true));
  document.getElementById("btnCancelSpawn").addEventListener("click", () => setMapSpawnArmed(false));
  window.addEventListener("keydown", e => {
    if (e.key === "Escape" && mapSpawnArmed) setMapSpawnArmed(false);
  });

  // 列车动态接入与外部信号/飞手反馈按钮
  document.getElementById("btnQuickDispatchTrain").addEventListener("click", () => world.dispatchTrainNow());
  document.getElementById("btnDispatchTrain").addEventListener("click", () => world.dispatchTrainNow());
  document.getElementById("btnDelayTrain").addEventListener("click", () => world.delayNextTrain(20));
  document.getElementById("btnToggleSignal").addEventListener("click", () => world.toggleTargetSignal());
  document.getElementById("btnSimPilotAck").addEventListener("click", () => world.triggerPilotAck());
  document.getElementById("btnSimPilotTurn").addEventListener("click", () => world.triggerPilotTurnAway());

  // 6. 右侧值守决策动作按钮、多手段人工接管点击与历史快照回看条
  document.getElementById("btnActionNotice").addEventListener("click", () => {
    const frame = world.getViewFrame();
    if (frame.reviewMode) return;
    const sel = frame.targets.find(t => t.id === frame.selectedTargetId);
    if (!sel) return;
    if (sel.disposition.stage === "cleared" || sel.lastObservation.mode === "controlled_landed") {
      world.resumeTargetWork(sel.id);
    } else if (sel.risk?.primaryAction === "rail_dispatch") {
      world.notifyRailDuty(sel.id);
    } else {
      world.executeCountermeasure(sel.id, sel.risk?.primaryActionMethodKey || null);
    }
  });
  document.getElementById("manualTrain").onclick=()=>world.notifyRailDuty();
  document.getElementById("btnActionRailDuty").addEventListener("click", () => {
    world.notifyRailDuty();
  });
  document.getElementById("btnSendToSandbox").addEventListener("click", () => {
    if (backendMode) {
      const selId = world.getViewFrame()?.selectedTargetId || null;
      switchPage("sandbox");
      sandboxReader?.openWithLiveTarget(selId);
      return;
    }
    loadLiveSnapshotIntoSandbox();
    switchPage("sandbox");
  });

  const reviewScrubber = document.getElementById("reviewScrubber");
  let isScrubbingReview = false;
  reviewScrubber.addEventListener("pointerdown", () => {
    isScrubbingReview = true;
  });
  window.addEventListener("pointerup", () => {
    isScrubbingReview = false;
  });
  reviewScrubber.addEventListener("input", () => {
    world.seekHistorySnapshot(Number(reviewScrubber.value));
  });
  reviewScrubber.addEventListener("change", () => {
    isScrubbingReview = false;
    world.seekHistorySnapshot(Number(reviewScrubber.value));
  });
  document.getElementById("btnReturnLive").addEventListener("click", () => {
    isScrubbingReview = false;
    world.exitReviewToLive();
  });

  // 辅助函数：将风险等级键转换为样式类名
  function riskToneClass(levelKey) {
    return `tone-${levelKey || "normal"}`;
  }
  function riskBgClass(levelKey) {
    return `bg-${levelKey || "normal"}`;
  }
  function scenarioTitle(key) {
    return { gust: "山口阵风", normal: "平风常态", busy: "农忙多机", clean: "净空手投" }[key] || "实时监测";
  }

  // 仅在 HTML 内容确实变化时才重写 DOM，避免倍速运行下每秒多次重建节点导致“点击落空”
  function setHtmlIfChanged(el, html) {
    if (el.__lastHtml !== html) {
      el.__lastHtml = html;
      el.innerHTML = html;
    }
  }

  // 列表类区域统一使用“事件委托 + pointerdown”响应点击：
  // 按下瞬间即触发，不依赖按下与抬起之间节点保持不变，彻底解决实时刷新列表难以点中的问题
  function delegatePress(containerId, selector, handler) {
    const box = document.getElementById(containerId);
    box.addEventListener("pointerdown", e => {
      if (e.button !== 0) return;
      const hit = e.target.closest(selector);
      if (hit && box.contains(hit)) handler(hit, e);
    });
  }

  // 右侧目标队列：点击任意行切换当前查看目标
  delegatePress("targetQueueList", "[data-select-target]", row => {
    world.selectTarget(row.getAttribute("data-select-target"));
  });

  // 右侧分级驱离手段预演列表（首屏直出区含顶部一键推荐按钮与折叠备选区共用）：支持一键执行推荐或人工越级接管
  for (const listId of ["cmPreviewList", "deviceCmBox"]) {
    delegatePress(listId, "[data-exec-cm]", btn => {
      const frame = world.getViewFrame();
      if (frame.reviewMode) return;
      const methodKey = btn.getAttribute("data-exec-cm");
      const tid = frame.selectedTargetId;
      if (tid && methodKey) {
        world.executeCountermeasure(tid, methodKey, { manualTakeover: true });
      }
    });
  }

  // 右下事件流：点击事件回看当时快照（后台实时世界继续运行；后端模式支持按事件修订号精准回看同秒多步）
  delegatePress("monitorEventList", "[data-seek-sec]", item => {
    if (backendMode) {
      const revRaw = item.dataset.seekRev;
      const rev = revRaw !== undefined && revRaw !== "" ? Number(revRaw) : undefined;
      return world.seekHistorySnapshot(Number(item.dataset.seekSec), item.dataset.seekTarget, rev);
    }
    const tid = item.getAttribute("data-seek-target");
    if (tid) world.selectTarget(tid);
    world.seekHistorySnapshot(Number(item.getAttribute("data-seek-sec")));
  });

  // 本地 file:// 模式下绑定计划改期弹窗、台账按钮与事件归档（Python 后端模式由 plansReader 独立接管）
  const shiftDialog = document.getElementById("shiftDialog");
  const shiftForm = document.getElementById("shiftForm");
  if (!backendMode) {
    document.getElementById("shiftCancel").onclick = () => shiftDialog.close();
    shiftForm.addEventListener("submit", e => {
      e.preventDefault();
      const current=world.getViewFrame().plans.find(p=>p.planId===shiftDialog.dataset.plan);
      const entry=document.getElementById("shiftFrom").value+"–"+document.getElementById("shiftTo").value;
      if(entry===shiftDialog.dataset.suggestion && entry!==current?.advice?.from+"–"+current?.advice?.to) {
        document.getElementById("shiftError").textContent="演练条件已变化，请重新打开查看最新建议。";
        return;
      }
      if (world.requestReschedule(shiftDialog.dataset.plan, document.getElementById("shiftFrom").value,
          document.getElementById("shiftTo").value)) shiftDialog.close();
      else document.getElementById("shiftError").textContent = "请检查时段是否有效，以及飞手或地块是否已被占用。";
    });
    document.getElementById("plansTableBody").addEventListener("click", e => {
      const btn = e.target.closest("button");
      if (!btn || world.getViewFrame().reviewMode) return;
      if (btn.dataset.reply) {
        world.resolveReschedule(btn.dataset.reply, btn.dataset.accept === "yes");
        return;
      }
      const focusId = btn.getAttribute("data-focus-live");
      if (focusId) {
        world.selectTarget(focusId);
        switchPage("monitor");
        const target = world.getViewFrame().targets.find(t => t.id === focusId);
        if (target) corridorMap.focusTarget(target.lastObservation.coord, 15.6);
        return;
      }
      const plan = world.getViewFrame().plans.find(p=>p.planId===btn.dataset.reschedPlan);
      if (!plan) return;
      shiftForm.reset();
      shiftDialog.dataset.plan = plan.planId;
      document.getElementById("shiftTitle").textContent = plan.shortCode + " 建议改期 · 原时段 " + plan.timeWindow;
      document.getElementById("shiftError").textContent = "手动调整另记为人工建议，发送后等待模拟回执。";
      // 先展示整段天气与资源冲突的计算结果，允许用户在发送前调整。
      const tip=plan.advice;
      shiftDialog.dataset.suggestion=tip.from?tip.from+"–"+tip.to:"";
      document.getElementById("shiftAdvice").textContent = "演练建议 · "+tip.message+
        (tip.from ? "。推荐 "+tip.from+"–"+tip.to+"，保留 "+tip.duration+" 分钟。全时段模拟风速峰值 "+tip.peak+" m/s，无雨，飞手和地块均空闲。" : "")+
        " 采用模拟分时天气，未接入预报服务。";
      document.getElementById("shiftFrom").value=tip.from || "";
      document.getElementById("shiftTo").value=tip.to || "";
      shiftDialog.showModal();
    });

    // 作业计划页事件归档：点击跳回实时监测并回看快照
    delegatePress("archiveEventList", "[data-arch-sec]", el => {
      const tid = el.getAttribute("data-arch-target");
      if (tid) world.selectTarget(tid);
      world.seekHistorySnapshot(Number(el.getAttribute("data-arch-sec")));
      switchPage("monitor");
    });
  }

  // 7. 渲染顶栏与「实时监测」全量视图帧
  function renderTopbar(frame) {
    document.getElementById("navAirborneCount").textContent = String(frame.targets.length);
    document.getElementById("clockDisplay").textContent = frame.clock;
    document.getElementById("topWindText").textContent = `${frame.wind.speed.toFixed(1)} m/s · ${frame.wind.bearingText}`;

    if (backendMode) return world.syncControls(frame);
    const pill = document.getElementById("liveStatusPill");
    const btnPP = document.getElementById("btnPlayPause");
    pill.classList.remove("is-paused", "is-review");
    if (frame.reviewMode) {
      pill.textContent = "历史回看";
      pill.classList.add("is-review");
      btnPP.textContent = "返回实时";
    } else if (frame.paused) {
      pill.textContent = "已暂停";
      pill.classList.add("is-paused");
      btnPP.textContent = "继续";
    } else {
      pill.textContent = "实时运行";
      btnPP.textContent = "暂停";
    }
  }

  function renderMonitorWorkspace(frame) {
    if (!frame) return;
    for(const id of ["autoWeather","autoArrivals"]) {
      const input=document.getElementById(id);
      input.checked=!!frame[id];
      input.disabled=!!frame.reviewMode || (backendMode && world.unavailable());
    }
    // (1) 走廊 HUD 态势统计
    const alertCount = frame.targets.filter(t => t.risk?.rank >= 3).length;
    document.getElementById("hudAirborneCount").textContent = `${frame.targets.length} 架`;
    const alertEl = document.getElementById("hudAlertCount");
    alertEl.textContent = `${alertCount} 架`;
    alertEl.className = `hud-val ${alertCount > 0 ? "tone-high" : "tone-normal"}`;
    document.getElementById("hudPlanCount").textContent = backendMode && !frame.monitorVersion ? "未接入" : `${frame.plans.length} 项`;

    document.getElementById("trainTimes").textContent="待进段 · "+frame.timetable.map(r=>r.code+" "+r.clock).join(" / ");
    const firstTrain = frame.trains[0];
    document.getElementById("hudTrainText").textContent = firstTrain
      ? (firstTrain.approaching
          ? `${firstTrain.code} ${Math.ceil(firstTrain.etaPortalSec)}s 进段`
          : `${firstTrain.code} · ${firstTrain.sectionName}`)
      : "当前区段无列车";

    // (2) 历史回看浮动条同步（用户按住拖动滑块期间绝不覆盖 value，防止滑块弹回拖不动）
    const reviewBanner = document.getElementById("reviewBanner");
    reviewBanner.hidden = !frame.reviewMode;
    if (frame.reviewMode) {
      document.getElementById("reviewClockText").textContent =
        `回看 ${frame.clock} ｜ 现场 ${frame.liveClock || frame.clock}`;
      reviewScrubber.min = String(Math.floor(frame.historyRange.minSec));
      reviewScrubber.max = String(Math.floor(frame.historyRange.maxSec));
      if (!isScrubbingReview) {
        reviewScrubber.value = String(Math.round(frame.worldSec));
      }
    }

    // (3) 底部抽屉风场与场景状态同步
    document.getElementById("drawerSummaryText").textContent =
      `${scenarioTitle(frame.scenarioKey)} · ${frame.wind.speed.toFixed(1)} m/s · ${frame.wind.bearingText}`;
    document.getElementById("drawerWindReadout").textContent =
      `${frame.wind.speed.toFixed(1)} m/s · ${frame.wind.bearingText}`;
    const holdWind = isDraggingWind || performance.now() < windEditHoldUntil;
    if (!holdWind && document.activeElement !== inputWindSpeed) {
      inputWindSpeed.value = String(frame.wind.speed);
      document.getElementById("valWindSpeed").textContent = `${frame.wind.speed.toFixed(1)} m/s`;
    }
    if (!holdWind && document.activeElement !== inputWindBearing) {
      inputWindBearing.value = String(frame.wind.bearing);
      document.getElementById("valWindBearing").textContent = `${frame.wind.bearing}°`;
    }
    document.querySelectorAll("#scenarioButtons [data-scenario]").forEach(btn => {
      btn.classList.toggle("is-active", btn.dataset.scenario === frame.scenarioKey);
    });

    // (4) 全局走廊地图与左下 250 m 局部预测窗渲染（含沙盘回传虚线预测对照层）
    corridorMap.renderFrame(frame);
    renderTrialOverlay(frame);
    closeupView.render(frame);

    // (5) 右侧在空目标优先级队列
    const sysTag = document.getElementById("sysRecommendTag");
    const usrTag = document.getElementById("userViewingTag");
    // 只有最高风险目标至少为「关注」时才提示系统优先关注，全场常态时不制造假告警
    const topTarget = frame.targets[0];
    sysTag.textContent = topTarget && topTarget.risk?.rank >= 2 ? `系统优先关注 ${topTarget.id}` : "当前无告警";
    usrTag.textContent = frame.selectedTargetId ? `当前查看 ${frame.selectedTargetId}` : "未选目标";

    const queueEl = document.getElementById("targetQueueList");
    if (frame.targets.length === 0) {
      setHtmlIfChanged(queueEl, `<div class="muted-hint" style="padding:8px;">当前走廊无在空无人机，可点击底部「地图投放目标」添加。</div>`);
    } else {
      const queueHtml = frame.targets
        .map(t => {
          const isSel = t.id === frame.selectedTargetId;
          const levelKey = t.risk?.levelKey || "normal";
          const curDist = t.prediction?.currentDist ?? t.lastObservation.railDist;
          const arrow = t.prediction?.closingRateMps > 0.14 ? "↓" : t.prediction?.closingRateMps < -0.14 ? "↑" : "";
          const subTtc = t.signalLost
            ? "信号中断 · 待复核"
            : t.prediction?.ttc100 === 0
              ? "已入 100m 近轨带"
              : t.prediction?.ttc100 !== null
                ? `${t.prediction.ttc100.toFixed(1)}s 入 100m 带`
                : "60s 未预计入带";
          return `
            <div class="target-row ${isSel ? "is-selected" : ""}" title="${subTtc}" role="option" aria-selected="${isSel}" data-select-target="${t.id}">
              <div class="t-id-badge ${riskBgClass(levelKey)}">${t.id}</div>
              <div class="t-main">
                <div class="t-title-line">
                  <span>${t.title}</span>
                  <span class="risk-pill ${riskToneClass(levelKey)}">${t.risk?.levelText || "常态"}</span>
                </div>
                <div class="t-sub-line">${t.registered ? (backendMode && !t.pilotName ? "模拟登记" : `${t.pilotName} · ${t.planCode}`) : (backendMode && t.response?.contactable ? "未报备 · 已模拟联系" : "身份待核验")} · ${subTtc}</div>
              </div>
              <div class="t-right">
                <span class="t-dist ${riskToneClass(levelKey)}">${curDist.toFixed(0)} m ${arrow}</span>
                <span class="muted-hint">${t.fieldCode}</span>
              </div>
            </div>
          `;
        })
        .join("");
      setHtmlIfChanged(queueEl, queueHtml);
    }

    // (6) 右侧选中目标详情、定量问答与 60 秒趋势图
    const selected = frame.targets.find(t => t.id === frame.selectedTargetId) || frame.targets[0] || null;
    renderSelectedTargetPanel(frame, selected);

    // (7) 右下实时事件流
    const evtEl = document.getElementById("monitorEventList");
    const evtHtml = frame.events
      .slice(0, 20)
      .map(ev => {
        const toneCls = ev.tone === "warn" ? "tone-evt-warn" : ev.tone === "ok" ? "tone-evt-ok" : "";
        return `
          <div class="event-item ${toneCls}" data-seek-sec="${ev.sec}" data-seek-rev="${ev.revision ?? ""}" data-seek-target="${ev.targetId || ""}">
            <div class="event-top">
              <span>${ev.title}</span>
              <span class="event-clock">${ev.clock}</span>
            </div>
            <div class="event-detail">${ev.detail}</div>
          </div>
        `;
      })
      .join("");
    setHtmlIfChanged(evtEl, evtHtml);
  }

  // 渲染选中目标详情与四步核销状态条
  function canCompare(target) {
    return target && !target.signalLost &&
      !["controlled_landed","forced_landed","resupply"].includes(target.lastObservation.mode);
  }

  function renderSelectedTargetPanel(frame, target) {
    document.getElementById("selectedTargetCard").hidden = !target;
    document.getElementById("responseCard").hidden = !target;
    document.getElementById("btnSendToSandbox").disabled = backendMode || frame.reviewMode || !canCompare(target);
    toksimBridgeUI?.syncTarget(frame, target);
    const closeupBadge = document.getElementById("closeupRiskBadge");
    const closeupTitle = document.getElementById("closeupTitle");

    if (!target) {
      document.getElementById("manualTrain").hidden=true;
      closeupBadge.className = "closeup-badge";
      closeupBadge.textContent = "待机";
      closeupTitle.textContent = "当前无选中目标";
      document.getElementById("detailTargetName").textContent = "暂无选中目标";
      document.getElementById("detailMetaLine").textContent = "可在地图投放新目标或切换运行场景";
      window.CloseupGraphics.renderDistanceTrendChart(distanceTrendCanvas, null);
      return;
    }

    const pred = target.prediction;
    const risk = target.risk;
    const obs = target.lastObservation;

    // 同步左下局部窗标题
    closeupBadge.textContent = risk.levelText;
    closeupBadge.className = `risk-pill closeup-badge ${riskToneClass(risk.levelKey)}`;
    closeupTitle.textContent = `${target.id} · ${target.title}（${target.fieldCode}）`;

    // 详情头与遥测元数据（未联网目标严格显示“未知”）
    const detailBadge = document.getElementById("detailRiskBadge");
    detailBadge.textContent = risk.levelText;
    detailBadge.className = `risk-pill ${riskToneClass(risk.levelKey)}`;
    document.getElementById("detailTargetName").textContent = `${target.id} · ${target.title}`;

    document.getElementById("activeJob").textContent = [obs.jobLabel,target.lastRiskChange].filter(Boolean).join(" · ");
    document.getElementById("reasonLead").textContent = risk.reasons[0] || "";
    const batText = obs.battery !== null ? `电量 ${obs.battery.toFixed(1)}%` : "电量 未知";
    const loadLabel = target.symbol === "sprayer" ? "药液" : "载荷";
    const loadText = obs.payload !== null ? `${loadLabel} ${obs.payload.toFixed(1)} kg` : "载荷 未知";
    const idText = target.registered ? (backendMode && !target.pilotName ? "模拟登记" : `${target.pilotName}（${target.planCode}）`) :
      backendMode && target.response?.contactable ? "未报备 · 已模拟联系" : "身份待核验";
    document.getElementById("detailMetaLine").textContent = `${target.modelName} · ${idText} · ${batText} · ${loadText}`;

    // 沙盘原时刻和当前滚动预测分列显示，目标切换时只读该架次的试算。
    const note = target.sandboxNote;
    const comparison = document.getElementById("liveComparison");
    comparison.hidden = !note;
    if (note) {
      const age = Math.max(0,Math.floor(frame.worldSec-note.sourceSec));
      const changed = frame.wind.speed !== note.windSpeed || frame.wind.bearing !== note.windBearing ||
        obs.battery !== note.battery || obs.payload !== note.payload ||
        JSON.stringify(pred.trainWindow ?? null) !== note.sourceTrain;
      const status = !canCompare(target) ? "暂停复核" : note.importClock ? "导入 " + note.importClock + " · " + (frame.paused?"暂停":"运行中") :
        age > 0 ? "已过 " + age + " s · 仅供回看" : changed ? "试算条件不同" : "同一时刻 · 仅对照";
      comparison.textContent = [
        target.id + " · 沙盘 " + note.sourceClock + " ｜" + status,
        // 试算记录保留原始精度，显示时再格式化。
        (+note.windSpeed.toFixed(1)) + " m/s · 吹向 " + (+note.windBearing.toFixed(1)) + "° · " +
          (+note.battery.toFixed(1)) + "% · " + (+note.payload.toFixed(2)) + " kg · 时延 " + note.delaySec + " s",
        "试算最近距轨  A " + note.a + " m / B " + note.b + " m（" + note.label + "）",
        frame.clock + " 监测预测最近 " + pred.minDist + " m · " + risk.levelText
      ].join("\n");
    }

    // 5 项核心定量问答
    document.getElementById("metricCurDist").textContent = `${pred.currentDist.toFixed(1)} m`;
    const rateAbs = Math.abs(pred.closingRateMps).toFixed(2);
    document.getElementById("metricTrendText").textContent =
      pred.trendState === "靠近铁路"
        ? `靠近铁路 ${rateAbs} m/s`
        : pred.trendState === "远离铁路"
          ? `远离铁路 ${rateAbs} m/s`
          : pred.trendState;

    // 近轨时间与列车交叠优先，完整来源保留在展开区。
    const entryTime=t=>t==null?"60 秒内未预计进入":t===0?"已进入":t.toFixed(1)+" 秒后";
    document.getElementById("metricTtc100").textContent = entryTime(pred.ttc100);
    document.getElementById("metricMinDist").textContent = `60s 预测最近 ${pred.minDist.toFixed(1)} m`;

    document.getElementById("metricTtc30").textContent = entryTime(pred.ttc30);
    document.getElementById("metricVcapText").textContent =
      `可用空速上限 ${pred.cap.toFixed(2)} m/s${pred.saturated ? " · 抗风饱和" : ""}`;

    document.getElementById("metricTrainPass").textContent = risk.trainPassText;
    const obsAge = Math.max(0, +(frame.worldSec - obs.sec).toFixed(1));
    document.getElementById("metricObsAge").textContent = target.signalLost
      ? `信号已中断 ${obsAge}s · 待复核`
      : `模拟输入 · ${target.sourceText} · 最近观测 ${obsAge}s 前`;

    // 渲染未来 60 秒距离趋势曲线
    if(document.getElementById("forecastDetail").open) window.CloseupGraphics.renderDistanceTrendChart(distanceTrendCanvas, target);

    // 后端模式使用整帧中的处置建议及可用事件，跳过本地脚本的操作流程。
    if (backendMode) {
      world.renderResponse(target);
      const list = document.getElementById("riskReasonList");
      // 首条已在摘要展示，展开区只补充其余原因。
      list.hidden = risk.reasons.length < 2 && !target.response.factors.length;
      list.replaceChildren(...[...risk.reasons.slice(1), ...target.response.factors].map(text => {
        const item = document.createElement("li");
        item.textContent = text;
        return item;
      }));
      return;
    }

    // 风险依据列表、分级响应徽章、多手段预演比选表与辅助决策建议
    const tierBadge = document.getElementById("responseTierBadge");
    const rTier = risk.responseTier || 0;
    tierBadge.textContent = "建议 " + rTier + " 级";
    tierBadge.className = `tier-badge ${rTier > 0 ? `tier-${rTier}` : ""}`;

    document.getElementById("verifyStatusPill").textContent = frame.reviewMode
      ? "历史回看 · 返回实时后可操作"
      : risk.verificationLabel;
    setHtmlIfChanged(
      document.getElementById("riskReasonList"),
      risk.reasons.map(r => `<li>${r}</li>`).join("")
    );

    // 首屏直接展示一至三级全部 7 类柔性驱离手段（含射程约束、60s 预演结果与人工接管按钮，无需点击展开折叠菜单）
    const deviceBoxEl = document.getElementById("deviceCmBox");
    const deviceListEl = document.getElementById("deviceCmList");
    const cms = pred.countermeasures || [];
    const showCmTable = !target.signalLost && cms.length > 0;
    document.getElementById("comparisonDetail").hidden = true;
    document.getElementById("verifyStepper").hidden = target.disposition.stage === "idle";
    deviceBoxEl.hidden = !showCmTable;
    if (showCmTable) {
      const activeKey = target.disposition.activeMethodKey;
      const recBannerEl = document.getElementById("deviceCmRecBanner");
      const recItem = risk.rank >= 2 ? cms.find(m => m.recommended && m.available) : null;
      const canExecRec = recItem && !frame.reviewMode && obs.mode !== "controlled_landed" &&
        !(activeKey === recItem.key && target.disposition.stage !== "cleared");
      recBannerEl.hidden = !canExecRec;
      if (canExecRec) {
        document.getElementById("deviceCmRecReason").textContent =
          `系统推荐：优先采用${recItem.tierTag}·${recItem.name}（${recItem.summaryText}）`;
        const recBtn = document.getElementById("btnExecRecCm");
        recBtn.dataset.execCm = recItem.key;
        recBtn.textContent = `★ 执行${recItem.tierTag}·${recItem.name}`;
      }
      const cmHtml = cms
        .map(m => {
          const isRec = risk.rank >= 2 && m.recommended;
          const isAct = activeKey === m.key && target.disposition.stage !== "cleared";
          const rowCls = `cm-row ${isRec ? "is-recommended" : ""} ${isAct ? "is-active-cm" : ""}`;
          let rightCtrl = "";
          if (frame.reviewMode) {
            rightCtrl = `<span class="cm-unavail">${isRec ? "★推荐" : m.feasible ? "可行" : "受限"}</span>`;
          } else if (isAct) {
            rightCtrl = `<span class="cm-unavail" style="color:#69d8ff;">执行中</span>`;
          } else if (m.available) {
            const btnLabel = isRec ? "★ 推荐" : m.feasible ? "执行" : "试执行";
            rightCtrl = `<button type="button" class="cm-act-btn ${isRec ? "is-rec" : ""}" data-exec-cm="${m.key}">${btnLabel}</button>`;
          } else {
            rightCtrl = `<span class="cm-unavail">超距/无号</span>`;
          }
          return `
            <div class="${rowCls}">
              <span class="cm-tier-tag">${m.tierTag}</span>
              <div class="cm-main-col">
                <span class="cm-name">${m.name}</span>
                <span class="cm-summary">${m.summaryText}</span>
              </div>
              <div>${rightCtrl}</div>
            </div>
          `;
        })
        .join("");
      setHtmlIfChanged(deviceListEl, cmHtml);
    }

    document.getElementById("adviceSummaryBox").textContent = frame.reviewMode
      ? `${risk.adviceSummary}（当前处于历史快照回看，点击顶栏「返回实时」后可执行现场处置）`
      : risk.adviceSummary;

    const btnNotice = document.getElementById("btnActionNotice");
    const btnRail = document.getElementById("btnActionRailDuty");
    const isForcedLanded = obs.mode === "forced_landed";
    const isIdleNormal = risk.rank === 1 && target.disposition.stage === "idle" && obs.mode !== "controlled_landed";
    btnNotice.disabled = Boolean(frame.reviewMode || isForcedLanded || isIdleNormal);
    document.getElementById("manualTrain").disabled=frame.reviewMode;
    btnRail.disabled = Boolean(frame.reviewMode);
    // 常态时不突出调整列车的操作，保留在下方手动演练中。
    const controls=btnRail.parentElement;
    controls.hidden=isIdleNormal;
    document.getElementById("manualTrain").hidden=!isIdleNormal;

    btnNotice.textContent = (risk.primaryActionLabel || "维持常态跟踪").replace(/^执行[一二三]级[：:]\s*/, "");
    btnRail.textContent = target.disposition.railDutyNotified ? "已通报行车" : "模拟通报行车";

    // 四步核销进度条高亮
    const st = target.disposition.stage;
    const stepStates = {
      notice: st !== "idle",
      ack: st === "ack_received" || st === "turning_away" || st === "cleared",
      turning: st === "turning_away" || st === "cleared",
      cleared: st === "cleared"
    };
    document.querySelectorAll("#verifyStepper .v-step").forEach(el => {
      const key = el.dataset.vstep;
      el.classList.remove("is-done", "is-active");
      if (key === "turning" && st === "turning_away") {
        el.textContent = obs.mode === "controlled_descending"
          ? "3. 受控降落中"
          : `3. 偏离中(${target.disposition.recedingStreak}/3)`;
        el.classList.add("is-active");
      } else {
        if (key === "turning") el.textContent = "3. 偏离/受控降";
        if (stepStates[key]) el.classList.add("is-done");
      }
    });
  }

  // 沙盘预测回传对照浮层（Python 后端与本地 JS 模式共用同一套地图虚线与顶部摘要卡片）
  const trialOverlay = document.getElementById("trialOverlay");
  const showTrial = document.getElementById("showTrial");
  function renderTrialOverlay(frame, focus = false) {
    if (!frame) return;
    const selected = frame.targets.find(t => t.id === frame.selectedTargetId);
    const saved = selected?.sandboxNote;
    const options = [saved, frame.fieldNote].filter(Boolean);
    const note = options.find(n => n.token === activeTrial);
    showTrial.hidden = !options.length || Boolean(note);
    trialOverlay.hidden = !note;
    if (displayedTrial === note?.token && !focus) return;
    displayedTrial = note?.token;
    corridorMap.showSandboxOverlay(note, focus);
    if (!note) return;
    const title = note.kind === "field" ? "田块 " + note.fieldCode : note.targetId + " 机";
    document.getElementById("trialTitle").textContent = title + " · 沙盘快照 " + note.sourceClock;
    document.getElementById("trialCaption").textContent = (+Number(note.windSpeed).toFixed(1)) + " m/s · 吹向 " +
      (+Number(note.windBearing).toFixed(1)) + "° · " + (+Number(note.battery).toFixed(1)) + "% · " +
      (+Number(note.payload).toFixed(2)) + " kg" + (note.label ? " · " + note.label : "");
    const values = document.getElementById("trialValues");
    const a = document.createElement("span"), b = document.createElement("span");
    a.textContent = "不干预 " + note.a + " m";
    b.textContent = (note.label || "方案 B") + " " + note.b + " m";
    values.replaceChildren("最近距轨　", a, "　", b);
  }
  showTrial.onclick = () => {
    const f = world.getViewFrame();
    if (!f) return;
    const selected = f.targets.find(t => t.id === f.selectedTargetId);
    const choices = [selected?.sandboxNote, f.fieldNote].filter(Boolean);
    activeTrial = (choices.find(n => n.token === lastTrial) || choices[0])?.token;
    renderTrialOverlay(f, true);
  };
  document.getElementById("hideTrial").onclick = () => {
    lastTrial = activeTrial;
    activeTrial = null;
    renderTrialOverlay(world.getViewFrame());
  };

  // =========================================================================
  // Python 模式在此挂载沙盘综合分析适配器与实时监测轮询，避开后续本地 JS 动画时钟。
  if (backendMode) {
    sandboxReader = window.createSandboxReader({
      getLiveFrame: () => world.getViewFrame(),
      async onHandoffSuccess(data) {
        activeTrial = data.note?.token ?? null;
        lastTrial = activeTrial;
        setDrawerExpanded(false);
        setMapSpawnArmed(false);
        switchPage("monitor");
        await world.refreshNow?.();
        if (data.targetId) world.selectTarget(data.targetId);
        requestAnimationFrame(() => {
          const f = world.getViewFrame();
          if (!f) return;
          renderTrialOverlay(f, true);
          const t = data.targetId && f.targets.find(x => x.id === data.targetId);
          if (t && !data.note) corridorMap.focusFlight(t);
        });
      }
    });
    plansReader = window.createPlansReader({
      getLiveFrame: () => world.getViewFrame(),
      onAcceptFrame(frame) {
        world.acceptFrame?.(frame);
      },
      onFocusMonitorTarget(targetId) {
        switchPage("monitor");
        world.selectTarget(targetId);
        requestAnimationFrame(() => {
          const t = world.getViewFrame()?.targets.find(x => x.id === targetId);
          if (t) corridorMap.focusFlight(t);
        });
      },
      onJumpSandboxField(fieldCode) {
        switchPage("sandbox");
        sandboxReader?.openWithField(fieldCode);
      },
      onSeekArchiveEvent(sec, targetId, rev, sessionId) {
        switchPage("monitor");
        world.seekHistorySnapshot(sec, targetId, rev, sessionId);
      }
    });
    toksimBridgeUI = window.createTokSimBridgeUI?.({
      getLiveFrame: () => world.getViewFrame(),
      corridorMap
    }) || null;
    world.start(frame => {
      renderTopbar(frame);
      renderMonitorWorkspace(frame);
      if (activePage === "sandbox") sandboxReader?.refreshTargets();
      if (activePage === "plans") plansReader?.render(frame);
      if (activePage === "scene3d") scene3dView.render(frame);
    });
    return;
  }

  // 8. 工作区 2：「推演沙盘」独立快照克隆与 157 候选田块 A/B 反事实对照
  // =========================================================================
  let sandboxBaseline = world.cloneSnapshotForSandbox();
  let sandboxNote = null;

  const sbWindSpeed = document.getElementById("sbWindSpeed");
  const sbWindBearing = document.getElementById("sbWindBearing");
  const sbBattery = document.getElementById("sbBattery");
  const sbPayload = document.getElementById("sbPayload");
  const sbDelaySec = document.getElementById("sbDelaySec");
  const sbMethodSelect = document.getElementById("sbMethodSelect");
  const sandboxFieldFilter = document.getElementById("sandboxFieldFilter");
  const sandboxFieldSelect = document.getElementById("sandboxFieldSelect");

  // 初始化候选田块筛选下拉框
  function populateSandboxFieldOptions() {
    const cat = sandboxFieldFilter.value;
    const list = cat === "all" ? candidateFields : candidateFields.filter(f => f.category === cat);
    sandboxFieldSelect.innerHTML = list
      .map(f => `<option value="${f.code}">${f.code} · ${f.name}（${f.innerBand || f.category}）</option>`)
      .join("");
  }
  populateSandboxFieldOptions();

  sandboxFieldFilter.addEventListener("change", () => {
    populateSandboxFieldOptions();
    if (sandboxFieldSelect.value) loadCandidateFieldIntoSandbox(sandboxFieldSelect.value);
  });
  sandboxFieldSelect.addEventListener("change", () => {
    if (sandboxFieldSelect.value) loadCandidateFieldIntoSandbox(sandboxFieldSelect.value);
  });

  // P01：滑块受步长限制会把电量、载荷等取整。用户没有手动拖动过的字段，
  // 计算时直接读取快照里的原始精度；只有被拖动过的字段才改用滑块值。
  const sandboxSliderKeys = new Map([
    [sbWindSpeed, "windSpeed"], [sbWindBearing, "windBearing"], [sbBattery, "battery"],
    [sbPayload, "payload"], [sbDelaySec, "pilotDelaySec"]
  ]);
  const sandboxTouched = new Set();
  sandboxSliderKeys.forEach((key, input) => {
    input.addEventListener("input", () => sandboxTouched.add(key));
  });
  // 读取沙盘参数：未改动 → 快照原值；已改动 → 滑块值。
  function sandboxParam(input) {
    const key = sandboxSliderKeys.get(input);
    const raw = Number(sandboxBaseline[key]);
    return sandboxTouched.has(key) || !Number.isFinite(raw) ? Number(input.value) : raw;
  }

  function syncSandboxSlidersToBaseline() {
    document.getElementById("syncTrialWind").checked = false;
    // 恢复基线：清空“已改动”记录，滑块只负责显示近似位置。
    sandboxTouched.clear();
    sbWindSpeed.value = String(sandboxBaseline.windSpeed);
    sbWindBearing.value = String(sandboxBaseline.windBearing);
    sbBattery.value = String(sandboxBaseline.battery);
    sbPayload.value = String(sandboxBaseline.payload);
    sbDelaySec.value = String(sandboxBaseline.pilotDelaySec);
    runSandboxSimulation();
  }

  function loadLiveSnapshotIntoSandbox() {
    const fresh = world.cloneSnapshotForSandbox();
    if (!fresh) return;
    sandboxBaseline = fresh;
    sandboxFieldSelect.selectedIndex = -1;
    document.getElementById("sandboxSourceSummary").textContent =
      `已导入实时时刻 ${sandboxBaseline.sourceClock} 的目标 ${sandboxBaseline.title}（地块 ${sandboxBaseline.fieldCode}），沙盘调参不影响后台实时监测。`;
    syncSandboxSlidersToBaseline();
  }

  function loadCandidateFieldIntoSandbox(fieldCode) {
    const field = world.getFieldByCode(fieldCode) || candidateFields.find(f => f.code === fieldCode);
    if (!field || !Array.isArray(field.coords)) return;
    if (![...sandboxFieldSelect.options].some(o=>o.value===fieldCode)) {
      sandboxFieldFilter.value = "all";
      populateSandboxFieldOptions();
    }
    sandboxFieldSelect.value = fieldCode;
    const route = physics.buildFieldWorkRoute(field.coords, world.getExposedSectionsXY());
    if (!route) return;
    const liveFrame = world.getViewFrame();
    const liveTrainInfo = world.computeFieldTrainWindow(route.centerLL, 60);
    sandboxBaseline = {
      sourceClock: liveFrame.clock,
      sourceSec: liveFrame.worldSec,
      windSpeed: liveFrame.wind.speed,
      windBearing: liveFrame.wind.bearing,
      fieldCode: field.code,
      fieldName: field.name,
      fieldCoords: field.coords.map(c => c.slice()),
      kind: "field",
      targetId: null,
      title: `候选地块 ${field.code} · ${field.name}`,
      modelName: "T25 农业植保机",
      symbol: "sprayer",
      registered: true,
      battery: 35,
      payload: 16,
      pilotDelaySec: 6,
      baseSpeed: 9.2,
      ratedPayload: 30,
      desiredSpeed: 3.0,
      exitDesiredSpeed: 4.6,
      startCoord: route.startLL,
      waypointIndex: 0,
      waypointsLL: route.waypointsLL,
      guideTargetLL: route.guideTargetLL,
      guideTargetName: `${field.name}外侧退避点`,
      trainWindow: liveTrainInfo ? liveTrainInfo.window : null
    };
    const trainNote = liveTrainInfo
      ? `实时列车表：+${liveTrainInfo.window[0]}s~+${liveTrainInfo.window[1]}s ${liveTrainInfo.trainCode} 经过${liveTrainInfo.sectionName}`
      : "实时列车表：未来 60s 对应露头段无列车经过";
    document.getElementById("sandboxSourceSummary").textContent =
      `已载入候选田块 ${field.code}（${field.name}，中心距露头轨 ${route.centerTrackDist} m；${trainNote}）。初始电量与载荷可在下方自由调整。`;
    syncSandboxSlidersToBaseline();
  }

  document.getElementById("btnCloneFromLive").addEventListener("click", loadLiveSnapshotIntoSandbox);
  document.getElementById("btnResetSandboxParams").addEventListener("click", syncSandboxSlidersToBaseline);
  const routeToggle = document.getElementById("showWorkRoute");
  routeToggle.addEventListener("change",runSandboxSimulation);
  // 切换地块时重新计算，回传只认最后一次可见试算。
  let trialSerial = 0;
  const handoff = document.getElementById("btnApplySandboxToLive");
  const importButton = document.getElementById("importTarget");
  const syncTrialWind = document.getElementById("syncTrialWind");
  syncTrialWind.onchange = () => updateHandoff(world.getViewFrame());
  function updateHandoff(frame) {
    const selected = frame.targets.find(t=>t.id===frame.selectedTargetId);
    const copy = document.getElementById("btnCloneFromLive");
    copy.disabled = !canCompare(selected) || frame.reviewMode;
    copy.textContent = selected ? "从监测复制 " + selected.id + " 机" : "监测暂无目标";
    const source = frame.targets.find(t=>t.flightId===sandboxBaseline.flightId);
    const block = frame.reviewMode ? "历史回看中，请先返回实时" :
      sandboxBaseline.kind==="field" ? "" :
      !source ? "原架次已结束，请重新导入" : !canCompare(source) ? "原目标已停飞或观测中断" : "";
    handoff.disabled = Boolean(block || !sandboxNote);
    const independent = sandboxBaseline.kind==="field";
    handoff.textContent = "仅带回对照";
    importButton.textContent = independent ? "加入实时监测并运行" : "同步至监测 " + sandboxBaseline.targetId + " 机";
    const busy = !independent && source && (source.lastObservation.mode!=="working" || source.disposition.stage!=="idle");
    importButton.disabled = handoff.disabled || busy;
    const windText = syncTrialWind.checked ? "将同步所有飞机风况" :
      "沿用监测风 " + frame.wind.speed.toFixed(1) + " m/s · " + frame.wind.bearing + "°";
    document.getElementById("handoffHint").textContent = block || (busy ? "原机不在作业中，仅可查看对照" :
      (independent ? sandboxBaseline.fieldCode + " 新增 1 架" : "保留原机位置及已飞航迹") + " · " + windText);
  }
  // 新架次生成后转到实时图并跟随目标。再次进入同一沙盘时同步原机，避免重复创建。
  importButton.addEventListener("click", () => {
    if (importButton.disabled || activePage!=="sandbox") return;
    const id = world.importSandboxTarget(sandboxBaseline,sandboxNote,syncTrialWind.checked);
    if (!id) {
      document.getElementById("handoffHint").textContent="导入条件已变化，请重新选择田块或导入当前目标";
      return;
    }
    activeTrial=null;
    lastTrial=sandboxNote.token;
    setDrawerExpanded(false);
    setMapSpawnArmed(false);
    switchPage("monitor");
    loadLiveSnapshotIntoSandbox();
    requestAnimationFrame(()=>{
      const frame=world.getViewFrame();
      const target=frame.targets.find(t=>t.id===id);
      if (!target) return;
      corridorMap.focusFlight(target);
      document.getElementById("selectedTargetCard").scrollIntoView({block:"nearest"});
    });
  });
  handoff.addEventListener("click", () => {
    if (sandboxNote && world.attachSandboxNote(sandboxNote)) {
      activeTrial = sandboxNote.token;
      setDrawerExpanded(false);
      if (document.getElementById("closeupCard").classList.contains("is-expanded"))
        document.getElementById("btnCloseupExpand").click();
      switchPage("monitor");
      requestAnimationFrame(()=>{
        const frame = world.getViewFrame();
        renderTrialOverlay(frame,true);
        const box = document.getElementById("liveComparison");
        if (sandboxNote.kind!=="field" && !box.hidden) box.scrollIntoView({block:"nearest"});
      });
    } else updateHandoff(world.getViewFrame());
  });

  [sbWindSpeed, sbWindBearing, sbBattery, sbPayload, sbDelaySec, sbMethodSelect].forEach(inp => {
    inp.addEventListener("input", runSandboxSimulation);
    inp.addEventListener("change", runSandboxSimulation);
  });

  function runSandboxSimulation() {
    // 内部计算保留原始精度，界面显示再单独格式化（P01）。
    const windSpeed = sandboxParam(sbWindSpeed);
    const windBearing = sandboxParam(sbWindBearing);
    const battery = sandboxParam(sbBattery);
    const payload = sandboxParam(sbPayload);
    const delaySec = sandboxParam(sbDelaySec);
    const methodKey = sbMethodSelect.value;

    document.getElementById("sbWindSpeedVal").textContent = `${windSpeed.toFixed(1)} m/s`;
    document.getElementById("sbWindBearingVal").textContent = `${+windBearing.toFixed(1)}°`;
    document.getElementById("sbBatteryVal").textContent = `${+battery.toFixed(1)}%`;
    document.getElementById("sbPayloadVal").textContent = `${payload.toFixed(1)} kg`;
    document.getElementById("sbDelaySecVal").textContent = `${delaySec} 秒`;

    const methodSpecMap = {
      sms_voice: { label: "一级·短信劝离", effectType: "fly_away", descent: 3.2 },
      acoustic: { label: "一级·声学驱离", effectType: "fly_away", descent: 3.2 },
      gps_spoof: { label: "二级·GPS诱导降落", effectType: "controlled_land", descent: 3.2 },
      em_directional: { label: "二级·电磁压制返航", effectType: "rth_origin", descent: 3.2 },
      companion_uav: { label: "二级·伴飞引导", effectType: "fly_away", descent: 3.2 },
      laser_dazzle: { label: "三级·激光眩目迫降", effectType: "rapid_brake_land", descent: 2.0 },
      capture_net: { label: "三级·捕捉网捕获", effectType: "net_capture", descent: 0.5 }
    };
    const spec = methodSpecMap[methodKey] || methodSpecMap.gps_spoof;
    document.getElementById("sbColBHeader").textContent = `方案 B（${spec.label}）`;

    const windVec = physics.windVectorFromBearing(windSpeed, windBearing);
    const sectionsXY = world.getExposedSectionsXY();
    const setup = {
      start: sandboxBaseline.startCoord,
      symbol:sandboxBaseline.symbol || "sprayer",job:sandboxBaseline.job,
      waypoints: sandboxBaseline.waypointsLL,
      originReturnLL: sandboxBaseline.waypointsLL?.[0] || sandboxBaseline.startCoord,
      guideTarget: sandboxBaseline.guideTargetLL,
      battery,
      payload,
      baseSpeed: sandboxBaseline.baseSpeed,
      ratedPayload: sandboxBaseline.ratedPayload,
      desiredSpeed: sandboxBaseline.desiredSpeed,
      exitDesiredSpeed: sandboxBaseline.exitDesiredSpeed,
      arrivalRadius: 12
    };

    // 方案 A：不干预继续原航线 vs 方案 B：按选定分级驱离手段物理效应推演 60 秒
    const simA = physics.simulate({
      setup,
      wind: windVec,
      sections: sectionsXY,
      trainWindow: sandboxBaseline.trainWindow,
      respondAt: null,
      effectType: "none",
      waypointIndex: sandboxBaseline.waypointIndex || 0
    });
    const simB = physics.simulate({
      setup,
      wind: windVec,
      sections: sectionsXY,
      trainWindow: sandboxBaseline.trainWindow,
      respondAt: delaySec,
      effectType: spec.effectType,
      descentDurationSec: spec.descent,
      waypointIndex: sandboxBaseline.waypointIndex || 0
    });

    document.getElementById("sbStageTitle").textContent =
      `${sandboxBaseline.title} · 方案 A（不干预）vs 方案 B（${spec.label}）`;
    document.getElementById("sbCapReadout").textContent =
      `当前电量/载荷下可用空速上限 V_cap = ${simA.cap.toFixed(2)} m/s（风向 ${physics.formatBearingText(windBearing)}）`;

    // 区分试算输入和监测输入，使用同一组局部变量保存当前页面算出的对照值。
    const {flightId,targetId,sourceClock,sourceSec,sourceTrain} = sandboxBaseline;
    const fieldOnly = sandboxBaseline.kind==="field";
    routeToggle.disabled = !fieldOnly;
    if (!fieldOnly) routeToggle.checked = false;
    document.getElementById("routeHint").textContent = fieldOnly ? "黄线 · 田内往返作业" : "选田后查看";
    document.getElementById("trialLegend").hidden = routeToggle.checked;
    if (routeToggle.checked) document.getElementById("sbStageTitle").textContent =
      sandboxBaseline.fieldCode + " · " + sandboxBaseline.fieldName + "　田界与计划作业航线";
    sandboxNote = {kind:fieldOnly?"field":"flight",token:++trialSerial,fieldCode:sandboxBaseline.fieldCode,
      flightId,targetId,sourceClock,sourceSec,sourceTrain,windSpeed,windBearing,battery,payload,
      delaySec,label:spec.label,a:simA.minTrackDist,b:simB.minTrackDist,
      routeA:simA.secSamples.map(s=>s.coord),routeB:simB.secSamples.map(s=>s.coord)};
    updateHandoff(world.getViewFrame());

    // 沙盘只描述模拟数值，不能把两条假设曲线当成已执行或已解除风险。
    const verdictEl = document.getElementById("sbVerdictBox");
    const delta = +(simB.minTrackDist - simA.minTrackDist).toFixed(1);
    verdictEl.textContent = "相同初始条件下，未来 60 秒最近距轨由 " + simA.minTrackDist +
      " m 变为 " + simB.minTrackDist + " m（" + (delta>0?"+":"") + delta + " m）。" +
      (simB.ttcNear === null ? "方案 B 未预计进入 100 m 范围。" :
        simB.ttcNear === 0 ? "起点已在 100 m 范围内。" : "方案 B 仍预计进入 100 m 范围。");

    const fmtTtc = val => (val === null ? "60s 未进入" : val === 0 ? "已处于带内" : `${val.toFixed(1)} 秒`);
    document.getElementById("sbCompareTbody").innerHTML = `
      <tr>
        <td>60s 最近距轨</td>
        <td class="${simA.minTrackDist <= 100 ? "tone-high" : ""}">${simA.minTrackDist} m</td>
        <td class="${simB.minTrackDist <= 100 ? "tone-warn" : "tone-normal"}">${simB.minTrackDist} m</td>
      </tr>
      <tr>
        <td>60s 结束距轨</td>
        <td>${simA.endTrackDist} m</td>
        <td class="${simB.endTrackDist <= 100 ? "tone-warn" : "tone-normal"}">${simB.endTrackDist} m</td>
      </tr>
      <tr>
        <td>入 100m 近轨带</td>
        <td>${fmtTtc(simA.ttcNear)}</td>
        <td>${fmtTtc(simB.ttcNear)}</td>
      </tr>
      <tr>
        <td>入 30m 核心区</td>
        <td>${fmtTtc(simA.ttcRed)}</td>
        <td>${fmtTtc(simB.ttcRed)}</td>
      </tr>
      <tr>
        <td>抗风补偿饱和</td>
        <td>${simA.saturated ? `饱和 (${simA.saturationSeconds}s)` : "正常"}</td>
        <td>${simB.saturated ? `饱和 (${simB.saturationSeconds}s)` : "正常"}</td>
      </tr>
    `;

    if (activePage !== "sandbox") return;
    window.CloseupGraphics.renderSandboxComparison(
      document.getElementById("sandboxMapCanvas"),
      document.getElementById("sandboxTrendCanvas"),
      {...sandboxBaseline,showRoute:routeToggle.checked},
      simA,
      simB,
      { speed: windSpeed, bearing: windBearing }
    );
  }

  // =========================================================================
  // 9. 工作区 3：「作业计划」报备管理、飞前改期联动与历史事件归档
  // =========================================================================
  const planFieldSelect = document.getElementById("planFieldSelect");
  (function initPlanFieldOptions() {
    const preferred = candidateFields.filter(f => f.category === "重点候选" || f.category === "条件关注");
    const list = preferred.length ? preferred : candidateFields;
    planFieldSelect.innerHTML = list
      .map(f => `<option value="${f.code}">${f.code} · ${f.name}（${f.category}）</option>`)
      .join("");
  })();

  document.getElementById("newPlanForm").addEventListener("submit", e => {
    e.preventDefault();
    const uavSel = document.getElementById("planUavModel");
    const symbol = uavSel.selectedOptions[0]?.dataset.symbol || "sprayer";
    const launchNow = document.getElementById("planLaunchNow").checked;
    world.addFlightPlan({
      fieldCode: planFieldSelect.value,
      pilotName: document.getElementById("planPilotName").value.trim(),
      phone: document.getElementById("planPilotPhone").value.trim(),
      uavModel: uavSel.value,
      symbol,
      timeWindow: document.getElementById("planTimeWindow").value.trim(),
      windLimit: Number(document.getElementById("planWindLimit").value),
      launchNow
    });
    if (launchNow) {
      switchPage("monitor");
    }
  });

  function renderPlansWorkspace(frame) {
    document.querySelector("#newPlanForm button[type=submit]").disabled = frame.reviewMode;
    const total = frame.plans.length;
    const activeCnt = frame.plans.filter(p => p.status.includes("作业中")).length;
    const warnCnt = frame.plans.filter(p => p.status.includes("预警")).length;
    const reschedCnt = frame.plans.filter(p => p.status.includes("已改期")).length;

    document.getElementById("planKpiRow").innerHTML = `
      <div class="kpi-card"><span>今日登记作业计划</span><strong>${total} 项</strong></div>
      <div class="kpi-card"><span>当前在飞作业</span><strong class="tone-normal">${activeCnt} 项</strong></div>
      <div class="kpi-card"><span>风速超限待改期</span><strong class="${warnCnt > 0 ? "tone-warn" : ""}">${warnCnt} 项</strong></div>
      <div class="kpi-card"><span>已确认错峰改期</span><strong class="tone-normal">${reschedCnt} 项</strong></div>
    `;

    document.getElementById("planWindCompareHint").textContent =
      `当前模拟风速 ${frame.wind.speed.toFixed(1)} m/s（${frame.wind.bearingText}），改期建议另核对整段模拟风雨、作业时长、飞手和地块占用`;

    const tbody = document.getElementById("plansTableBody");
    const planRowsHtml = frame.plans
      .map(p => {
        const statusTone = p.status.includes("预警") ? "tone-warn" :
          ["作业中","已改期"].includes(p.status) ? "tone-normal" : "";
        // 计划状态取自世界帧，不能在 UI 内用另一套风速条件推断。
        const bounds = p.timeWindow.match(/^(\d\d:\d\d)[–-](\d\d:\d\d)$/);
        const now = frame.clock.slice(0,5);
        const outside = p.linkedTargetId && bounds && (now < bounds[1] || now >= bounds[2]);
        let actionBtns = "";
        if (frame.reviewMode) {
          actionBtns = "历史回看";
        } else if (p.linkedTargetId) {
          actionBtns = `<button type="button" class="btn-subtle btn-xs" data-focus-live="${p.linkedTargetId}">定位在飞目标 (${p.linkedTargetId})</button>`;
        } else if (p.pendingWindow) {
          actionBtns = `<button type="button" class="btn-primary btn-xs" data-reply="${p.planId}" data-accept="yes">模拟确认</button>
            <button type="button" class="btn-subtle btn-xs" data-reply="${p.planId}" data-accept="no">模拟拒绝</button>`;
        } else if (p.status.startsWith("待飞")) {
          actionBtns = `<button type="button" class="btn-warn btn-xs" data-resched-plan="${p.planId}">${p.advice?.from ? "建议 "+p.advice.from+"–"+p.advice.to : p.advice?.original?.reasons.length ? "需人工复核" : "查看建议"}</button>`;
        }

        return `
          <tr>
            <td><strong>${p.shortCode}</strong></td>
            <td>${p.fieldCode} · ${p.fieldName}</td>
            <td>${p.pilotName}<br/><span class="muted-hint">${p.phone}</span></td>
            <td>${p.uavModel}<br/><span class="muted-hint">${p.windLimit == null ? "沙盘模拟" : "上限 "+p.windLimit.toFixed(1)+" m/s"}</span></td>
            <td>${p.timeWindow}</td>
            <td><span class="risk-pill ${statusTone}">${p.status}</span>${p.shiftWarning ? '<small class="pending-shift">人工时段待复核 · '+p.shiftWarning+'</small>' : ""}${outside ? '<small class="pending-shift">计划时段外</small>' : ""}${p.pendingWindow ? `<small class="pending-shift">待回执 · ${p.pendingWindow}</small>` : ""}</td>
            <td>${actionBtns}</td>
          </tr>
        `;
      })
      .join("");
    setHtmlIfChanged(tbody, planRowsHtml);

    // 右侧完整历史事件归档
    const archEl = document.getElementById("archiveEventList");
    const archHtml = frame.events
      .map(ev => `
        <div class="event-item" data-arch-sec="${ev.sec}" data-arch-target="${ev.targetId || ""}">
          <div class="event-top">
            <span>${ev.title}</span>
            <span class="event-clock">${ev.clock}</span>
          </div>
          <div class="event-detail">${ev.detail}</div>
        </div>
      `)
      .join("");
    setHtmlIfChanged(archEl, archHtml);
  }

  // =========================================================================
  // 10. 订阅世界状态更新并启动连续 requestAnimationFrame 主循环
  // =========================================================================
  world.subscribe(frame => {
    renderTopbar(frame);
    if (activePage === "sandbox") updateHandoff(frame);
    if (activePage === "monitor") {
      renderMonitorWorkspace(frame);
    } else if (activePage === "plans") {
      renderPlansWorkspace(frame);
    } else if (activePage === "scene3d") {
      scene3dView.render(frame);
    }
  });

  // 保持默认快照时钟和滑块一致，首次打开沙盘前同步摘要。
  loadLiveSnapshotIntoSandbox();

  // 首帧渲染
  const initialFrame = world.getViewFrame();
  renderTopbar(initialFrame);
  renderMonitorWorkspace(initialFrame);

  let lastRafTs = performance.now();
  let lastScene3dTs = 0;
  function animationLoop(nowTs) {
    const realDeltaSec = Math.min(0.25, Math.max(0, (nowTs - lastRafTs) / 1000));
    lastRafTs = nowTs;
    world.advanceTime(realDeltaSec);
    if (activePage === "scene3d" && nowTs - lastScene3dTs > 100) {
      lastScene3dTs = nowTs;
      scene3dView.render(world.getViewFrame());
    }
    requestAnimationFrame(animationLoop);
  }
  requestAnimationFrame(animationLoop);
})();
