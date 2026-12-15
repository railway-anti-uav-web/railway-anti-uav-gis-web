// 铁路低空安全平面运动学与滚动 60 秒轨迹预测动力学引擎。
// 核心职责：
// 1. 经纬度与局部米制平面坐标（以三河口走廊中心为基准）双向投影；
// 2. 根据无人机剩余电量、当前挂载重量计算实时最大空速上限 V_cap；
// 3. 合成期望航速与环境风矢量，解算抗风补偿饱和与真实对地漂移速度；
// 4. 独立计算各露头铁路段最近距离与投影点（短隧地下段严格豁免红/橙风险带）；
// 5. 为候选田块自动生成往返作业航线与远离铁路一侧的安全退避点。
// 纯运动学模型也可由 Node 单独加载，浏览器仍使用原入口。
(function(root,factory){
  if(typeof module==="object" && module.exports) module.exports=factory();
  else root.PhysicsEngine=factory();
})(globalThis,function () {
  // 物理积分步长（秒）与默认滚动预测窗口（秒）
  const DT = 0.1;
  const HORIZON = 60;

  // 三河站—大杨家坳走廊局部平面投影基准点
  const REF_LAT = 31.2702;
  const REF_LNG = 115.2078;
  const M_PER_LAT = 111132;
  const M_PER_LNG = 111320 * Math.cos((REF_LAT * Math.PI) / 180);

  // 铁路地面风险带标准阈值（米）
  const CORE = 30;
  const NEAR = 100;

  // 将 [纬度, 经度] 转换为局部平面米制坐标 { x: 东向米, y: 北向米 }
  function llToXY([lat, lng]) {
    return {
      x: (lng - REF_LNG) * M_PER_LNG,
      y: (lat - REF_LAT) * M_PER_LAT
    };
  }

  // 将局部平面米制坐标 { x, y } 还原为 [纬度, 经度]
  function xyToLL({ x, y }) {
    return [
      REF_LAT + y / M_PER_LAT,
      REF_LNG + x / M_PER_LNG
    ];
  }

  // 根据剩余电量百分比与当前载荷计算最大可用空速上限 V_cap（m/s）
  // 电量低于 25% 时出现明显低压限功率衰减；满电高电压段（>40%）具备充足峰值推力余量以支撑常规顶风往返折返作业
  function computeVcap(batteryPct, payloadKg, baseSpeed = 9, ratedPayload = 30) {
    const safeBattery = Number.isFinite(batteryPct) ? batteryPct : 65;
    const safePayload = Number.isFinite(payloadKg) ? payloadKg : 0;
    const lowBatFactor = Math.min(1, Math.max(0.35, safeBattery / 25));
    const highVoltReserve = safeBattery > 40 ? 1 + 0.35 * Math.min(1, (safeBattery - 40) / 45) : 1;
    const loadFraction = ratedPayload > 0 ? Math.min(1, Math.max(0, safePayload / ratedPayload)) : 0;
    return baseSpeed * lowBatFactor * highVoltReserve * (1 - 0.30 * loadFraction);
  }

  // 按标准罗盘方位角（0° 正北顺时针，表示风吹去的方向）计算风场平面速度矢量
  function windVectorFromBearing(windSpeed, bearingDeg = 206) {
    const norm = ((Number(bearingDeg) % 360) + 360) % 360;
    const rad = (norm * Math.PI) / 180;
    return {
      x: windSpeed * Math.sin(rad),
      y: windSpeed * Math.cos(rad)
    };
  }

  // 兼容旧版 AnyLogic 角度（正东逆时针）风矢量换算
  function windVector(windSpeed, anyLogicDirection = 244) {
    const bearingDeg = ((450 - anyLogicDirection) % 360 + 360) % 360;
    return windVectorFromBearing(windSpeed, bearingDeg);
  }

  // 将 AnyLogic 角度换算为标准罗盘方位角（0° 正北顺时针）
  function compassBearingFromAnyLogic(direction = 244) {
    return Math.round(((450 - direction) % 360 + 360) % 360);
  }

  // 将标准罗盘方位角格式化为易读方向文本，例如 "206° 西南"
  function formatBearingText(bearingDeg) {
    const norm = Math.round(((Number(bearingDeg) % 360) + 360) % 360);
    const dirs = ["正北", "东北", "正东", "东南", "正南", "西南", "正西", "西北"];
    const idx = Math.round(norm / 45) % 8;
    return `${norm}° ${dirs[idx]}`;
  }

  // 单步运动学积分：
  // 飞控尝试以空速向量 (desired - wind) 抵消风漂；若所需空速超过 V_cap，则发生抗风补偿饱和，产生顺风偏航
  function stepKinematics(position, desired, wind, cap, dt = DT) {
    const required = {
      x: desired.x - wind.x,
      y: desired.y - wind.y
    };
    const reqSpeed = Math.hypot(required.x, required.y);
    const ratio = reqSpeed > 0 ? Math.min(1, cap / reqSpeed) : 1;
    const vx = wind.x + required.x * ratio;
    const vy = wind.y + required.y * ratio;
    return {
      position: {
        x: position.x + vx * dt,
        y: position.y + vy * dt
      },
      groundVelocity: { x: vx, y: vy },
      groundSpeed: Math.hypot(vx, vy),
      requiredAirspeed: reqSpeed,
      saturated: reqSpeed > cap + 1e-4
    };
  }

  // 每个架次带独立的任务进度。预测只推进副本，不能提前消耗实况的电量、载荷或等待时间。
  function createJob(symbol,home,battery,payload,baseSpeed,ratedPayload) {
    const phase = symbol==="camera" ? "前往取景点" : symbol==="cargo" ? "载货去程" : "田内往返";
    return {symbol,home,phase,battery,payload,baseSpeed,ratedPayload,initialLoad:payload,wait:0};
  }

  // 普通民用作业按航点推进，取景、卸货和补给分别占用演练时间。返程保留风漂影响。
  function advanceJob(job,position,waypoints,index,speed,dt) {
    const near=p=>Math.hypot(position.x-p.x,position.y-p.y)<=Math.max(0.05,speed*dt);
    const {symbol}=job;
    if(job.phase==="落地") return {stopped:true};
    if(job.wait>0) {
      job.wait=Math.max(0,job.wait-dt);
      const grounded=job.phase==="落地补给";
      if(job.wait<1e-6) {
        job.wait=0;
        if(grounded) {
          job.battery=88;
          job.payload=job.initialLoad || (symbol==="sprayer"?12:0);
          job.phase=symbol==="cargo"?"载货去程":"田内往返";
          job.restarted=true;
        } else if(symbol==="cargo") {
          job.phase="空载返程";
          job.payload=0;
        } else job.phase="取景返航";
      }
      return {stopped:grounded,hover:!grounded};
    }
    const low=job.battery<=13 || (symbol==="sprayer" && job.payload<=0);
    if(low) job.phase="返航补给";
    const returning=["返航补给","取景返航","作业返航"].includes(job.phase);
    if(returning) {
      if(!near(job.home)) return {goal:job.home};
      job.phase=symbol==="camera"?"落地":"落地补给";
      job.wait=symbol==="camera"?0:6;
      return {stopped:true};
    }
    if(near(waypoints[index])) {
      if(symbol==="camera" && index===waypoints.length-1) {
        job.phase="悬停取景";
        job.wait=5;
        return {hover:true};
      }
      if(symbol==="cargo" && job.phase==="载货去程" && (index>0 || !near(job.home))) {
        job.phase="卸货";
        job.wait=4;
        return {hover:true,advance:true};
      }
      if(index===waypoints.length-1) {
        job.phase="作业返航";
        return {goal:job.home};
      }
    }
    return {};
  }

  // 单步航点跟踪：实况世界推进与未来 60 秒滚动快进预测共用此函数，保证推演与实际飞行物理完全一致
  function advanceRoute({ position, waypoints, waypointIndex, desiredSpeed, wind, cap, overrideTarget, job, dt = DT }) {
    let nextIdx = waypointIndex || 0;
    if(job && !overrideTarget) {
      const action=advanceJob(job,position,waypoints,nextIdx,desiredSpeed,dt);
      if(action.stopped) return {position,groundVelocity:{x:0,y:0},groundSpeed:0,
        saturated:false,remainingToTarget:0,waypointIndex:0};
      cap=computeVcap(job.battery,job.payload,job.baseSpeed,job.ratedPayload);
      // 在内部保留小数，仅界面显示时四舍五入。
      job.battery=Math.max(0,job.battery-0.018*dt);
      if(job.phase==="田内往返") job.payload=Math.max(0,job.payload-0.015*dt);
      if(action.advance) nextIdx=(nextIdx+1)%waypoints.length;
      if(action.hover) return {...stepKinematics(position,{x:0,y:0},wind,cap,dt),waypointIndex:nextIdx,remainingToTarget:0};
      if(action.goal) overrideTarget=action.goal;
    }
    if (!overrideTarget && waypoints && waypoints.length > 1) {
      const curWp = waypoints[nextIdx % waypoints.length];
      // 以一个仿真步的距离到点换向，避免窄田内提前数米切弯、跳过相邻航点。
      if (Math.hypot(position.x - curWp.x, position.y - curWp.y) <= Math.max(0.05, desiredSpeed*dt)) {
        nextIdx = (nextIdx + 1) % waypoints.length;
      }
    }
    const target = overrideTarget || (waypoints && waypoints.length ? waypoints[nextIdx % waypoints.length] : position);
    const dx = target.x - position.x;
    const dy = target.y - position.y;
    const distance = Math.hypot(dx, dy);
    const factor = distance > 0.05 ? Math.min(desiredSpeed, distance / dt) / distance : 0;
    const step = stepKinematics(position, { x: dx * factor, y: dy * factor }, wind, cap, dt);
    return {
      ...step,
      waypointIndex: nextIdx,
      remainingToTarget: distance
    };
  }

  // 计算目标到所有地面露头铁路折线段的最近距离、最近点坐标、所属露头段索引及段内里程
  // 注意：短隧地下段不在 sections 中传入，严格落实地下短隧豁免规则
  function nearestOnTrackDetailed(position, sections, flatEnds = false) {
    let nearest = Infinity;
    let bestPoint = { x: position.x, y: position.y };
    let bestSectionIndex = -1;
    let bestAlongMeters = 0;

    for (let sIdx = 0; sIdx < sections.length; sIdx++) {
      const line = sections[sIdx];
      let accLen = 0;
      for (let i = 1; i < line.length; i++) {
        const a = line[i - 1];
        const b = line[i];
        const dx = b.x - a.x;
        const dy = b.y - a.y;
        const segLenSq = dx * dx + dy * dy;
        const segLen = Math.sqrt(segLenSq);
        if (!segLenSq) continue;

        const f = ((position.x - a.x) * dx + (position.y - a.y) * dy) / segLenSq;
        if (flatEnds && ((i === 1 && f < 0) || (i === line.length - 1 && f > 1))) {
          accLen += segLen;
          continue;
        }
        const t = Math.max(0, Math.min(1, f));
        const px = a.x + t * dx;
        const py = a.y + t * dy;
        const dist = Math.hypot(position.x - px, position.y - py);
        if (dist < nearest) {
          nearest = dist;
          bestPoint = { x: px, y: py };
          bestSectionIndex = sIdx;
          bestAlongMeters = accLen + t * segLen;
        }
        accLen += segLen;
      }
    }
    return {
      distance: nearest,
      point: bestPoint,
      sectionIndex: bestSectionIndex,
      alongSectionMeters: bestAlongMeters
    };
  }

  // 简版最近点查询（保持向下兼容）
  function nearestOnTrack(position, sections, flatEnds = false) {
    const res = nearestOnTrackDetailed(position, sections, flatEnds);
    return { distance: res.distance, point: res.point };
  }

  // 计算点到地面露头铁路的最近平面距离（米）
  function distanceToTrack(position, sections, flatEnds = false) {
    return nearestOnTrackDetailed(position, sections, flatEnds).distance;
  }

  // 根据任意候选田块多边形顶点自动生成内部往返植保航线及远离铁轨一侧的安全退避点
  function buildFieldWorkRoute(coords, sectionsXY) {
    if (!Array.isArray(coords) || coords.length < 3) return null;
    const pts = coords.map(llToXY);
    let best = null;
    // 旋转田界，找出田内可完成两趟平行作业及转弯的矩形，避免外接框跨到邻田。
    for (let angle = 0; angle < Math.PI; angle += Math.PI / 12) {
      const c = Math.cos(angle), s = Math.sin(angle);
      const poly = pts.map(p => ({ x:p.x*c + p.y*s, y:p.y*c - p.x*s }));
      const ys = poly.map(p => p.y);
      const bottom = Math.min(...ys), height = Math.max(...ys) - bottom;
      if (height < 0.1) continue;
      // 按交点奇偶配对，凹形地块同一高度可能有多个可用区间。
      function spans(y) {
        const cuts = [];
        poly.forEach((a,i) => {
          const b = poly[(i+1)%poly.length];
          if ((a.y > y) !== (b.y > y)) cuts.push(a.x+(b.x-a.x)*(y-a.y)/(b.y-a.y));
        });
        cuts.sort((a,b)=>a-b);
        const segments = [];
        for(let i=1; i<cuts.length; i+=2) segments.push([cuts[i-1],cuts[i]]);
        return segments;
      }
      for (let i=1; i<10; i++) {
        const y0 = bottom + height*i/11;
        let common = spans(y0), last = y0;
        for (let j=i+1; j<=10 && common.length; j++) {
          const y1 = bottom + height*j/11;
          // 逐层求交，额外检查顶点两侧，防止连接航段穿越田界凹口。
          const levels = [y1, ...ys.filter(y=>y>=last && y<=y1).flatMap(y=>[y-1e-6,y+1e-6])];
          for (const y of levels) {
            const intervals = spans(y);
            common = common.flatMap(([l,r])=>intervals.map(([a,b])=>[Math.max(l,a),Math.min(r,b)]))
              .filter(([l,r])=>r-l>0.1);
          }
          last=y1;
          for (const [l,r] of common) {
            const area=(r-l)*(y1-y0);
            if (best && area<=best.area) continue;
            const x0=l+(r-l)*0.08, x1=r-(r-l)*0.08;
            const ll=(x,y)=>({x:x*c-y*s,y:x*s+y*c});
            const corners=[ll(x0,y0),ll(x1,y0),ll(x1,y1),ll(x0,y1)];
            if (x1-x0<y1-y0) corners.unshift(corners.pop());
            best={area,corners,center:ll((x0+x1)/2,(y0+y1)/2),spanX:x1-x0,spanY:y1-y0};
          }
        }
      }
    }
    if (!best) return null;
    const {corners,center:{x:cx,y:cy},spanX,spanY}=best;
    // 沿内接矩形长边往返。偶数趟扫完退回同侧，连接段也留在田内。
    const passes=2*Math.max(2,Math.min(6,Math.ceil(Math.min(spanX,spanY)/16)));
    const wpXY=[];
    for(let i=0;i<passes;i++) {
      const u=i/(passes-1);
      const row=[0,1].map(j=>({
        x:corners[j].x*(1-u)+corners[3-j].x*u,
        y:corners[j].y*(1-u)+corners[3-j].y*u
      }));
      wpXY.push(...(i%2?row.reverse():row));
    }

    // 计算田块中心相对最近露头铁路的法向远离方向，生成安全退避降落点
    const centerInfo = sectionsXY && sectionsXY.length
      ? nearestOnTrackDetailed({ x: cx, y: cy }, sectionsXY, false)
      : { distance: 300, point: { x: cx, y: cy - 200 } };
    let awayX = cx - centerInfo.point.x;
    let awayY = cy - centerInfo.point.y;
    const awayNorm = Math.hypot(awayX, awayY) || 1;
    awayX /= awayNorm;
    awayY /= awayNorm;

    // 演练参考点不属于田内作业航线，不参与田界检查。
    const retreatDist = Math.max(55, Math.min(115, Math.max(spanX, spanY) * 0.55));
    const guideXY = {
      x: cx + awayX * retreatDist,
      y: cy + awayY * retreatDist
    };

    return {
      centerLL: xyToLL({ x: cx, y: cy }),
      startLL: xyToLL(wpXY[0]),
      waypointsLL: wpXY.map(xyToLL),
      guideTargetLL: xyToLL(guideXY),
      centerTrackDist: +centerInfo.distance.toFixed(1)
    };
  }

  // 固定时长轨迹快速仿真：支持多种分级柔性驱离物理效应预演
  // effectType 取值：
  // - "none"            : 不干预，维持原定航点飞行
  // - "fly_away"        : 飞手受劝或声学/伴飞引导飞往外侧安全退避点（受机体最大空速 V_cap 约束）
  // - "rth_origin"      : 定向电磁压制切断遥控后触发飞控失联原路返航（飞向起飞/补给原点）
  // - "controlled_land" : GPS 导航欺骗诱导原地平稳受控降落（悬停姿态全力抗风，数秒内触地停桨）
  // - "rapid_brake_land": 低功率激光眩目 + 全频段压制紧急制动迫降
  // - "net_capture"     : 近距柔性捕捉网无损捕获（缠绕回收，水平位移归零）
  function simulate({
    setup,
    wind,
    sections,
    trainWindow = null,
    respondAt = null,
    customTarget = null,
    startOverride = null,
    horizon = HORIZON,
    waypointIndex = 0,
    effectType = null,
    descentDurationSec = 3.5
  }) {
    const resolvedEffect = effectType || (respondAt === null ? "none" : "fly_away");
    const startLL = startOverride || setup.start;
    let position = llToXY(startLL);
    const targets = (setup.waypoints || [startLL]).map(llToXY);
    const originXY = setup.originReturnLL ? llToXY(setup.originReturnLL) : targets[0];
    const exitXY = resolvedEffect === "none"
      ? null
      : resolvedEffect === "rth_origin"
        ? originXY
        : llToXY(customTarget || setup.guideTarget || startLL);
    const cap = computeVcap(setup.battery, setup.payload, setup.baseSpeed, setup.ratedPayload);

    const pathLL = [startLL.slice()];
    const frames = [pathLL[0]];
    const bands = [];
    const saturation = [];
    const trackDistances = [];
    const bandDistances = [];
    const secSamples = [];

    const job=setup.symbol ? {...(setup.job || createJob(setup.symbol,position,setup.battery,setup.payload,setup.baseSpeed,setup.ratedPayload)),
      battery:setup.battery,payload:setup.payload} : null;
    let index = waypointIndex;
    let saturatedSteps = 0;
    let ttcRed = null;
    let ttcNear = null;
    let overlap = false;
    let nearOverlap = false;
    let reached = false;
    let arrival = null;
    let closest = Infinity;

    const totalSteps = Math.round(horizon / DT);
    for (let step = 0; step <= totalSteps; step++) {
      const elapsed = +(step * DT).toFixed(1);
      let saturated = false;

      if (step > 0) {
        const activeIntervention = resolvedEffect !== "none" && respondAt !== null && elapsed >= respondAt;
        if (
          activeIntervention &&
          (resolvedEffect === "controlled_land" || resolvedEffect === "rapid_brake_land" || resolvedEffect === "net_capture")
        ) {
          const landSpan = resolvedEffect === "net_capture" ? 0.4 : resolvedEffect === "rapid_brake_land" ? 2.0 : descentDurationSec;
          if (elapsed < respondAt + landSpan) {
            // 受控竖直下降阶段：水平期望速度归零，100% 可用推力用于抵消水平风漂
            const hoverStep = stepKinematics(position, { x: 0, y: 0 }, wind, cap, DT);
            position = hoverStep.position;
            saturated = hoverStep.saturated;
            if (saturated) saturatedSteps++;
          } else {
            // 已平稳触地或被捕捉网捕获：对地静止，补齐后续时间采样
            reached = true;
            arrival = elapsed;
          }
          const coord = xyToLL(position);
          frames.push(coord);
          if (step % 10 === 0) pathLL.push(coord);
        } else {
          const isExiting = Boolean(activeIntervention && exitXY);
          const wantSpeed = isExiting ? (setup.exitDesiredSpeed || Math.max(4.4, setup.desiredSpeed)) : setup.desiredSpeed;
          const motion = advanceRoute({
            position,
            waypoints: targets, job,
            waypointIndex: index,
            desiredSpeed: wantSpeed,
            wind,
            cap,
            overrideTarget: isExiting ? exitXY : null,
            dt: DT
          });
          index = motion.waypointIndex;
          position = motion.position;
          if (motion.saturated) saturatedSteps++;
          saturated = motion.saturated;
          const coord = xyToLL(position);
          frames.push(coord);
          if (step % 10 === 0) pathLL.push(coord);
        }
      }

      const distance = distanceToTrack(position, sections, false);
      const bandDistance = distanceToTrack(position, sections, true);
      trackDistances.push(distance);
      bandDistances.push(bandDistance);
      closest = Math.min(closest, distance);

      const band = bandDistance <= CORE ? 2 : bandDistance <= NEAR ? 1 : 0;
      bands.push(band);
      saturation.push(saturated);

      if (step % 10 === 0) {
        secSamples.push({
          sec: Math.round(elapsed),
          dist: +distance.toFixed(1),
          bandDist: +bandDistance.toFixed(1),
          band,
          coord: frames[frames.length - 1]
        });
      }

      const inTrainWin = Boolean(trainWindow && elapsed >= trainWindow[0] && elapsed <= trainWindow[1]);
      if (bandDistance <= NEAR) {
        if (ttcNear === null) ttcNear = elapsed;
        if (inTrainWin) nearOverlap = true;
      }
      if (bandDistance <= CORE) {
        if (ttcRed === null) ttcRed = elapsed;
        if (inTrainWin) overlap = true;
      }

      const reachedExitPad =
        exitXY &&
        resolvedEffect !== "controlled_land" &&
        resolvedEffect !== "rapid_brake_land" &&
        resolvedEffect !== "net_capture" &&
        respondAt !== null &&
        elapsed >= respondAt &&
        Math.hypot(position.x - exitXY.x, position.y - exitXY.y) <= (setup.arrivalRadius || 12);

      if (reached || reachedExitPad) {
        reached = true;
        if (arrival === null) arrival = elapsed;
        if (pathLL[pathLL.length - 1] !== frames[frames.length - 1]) {
          pathLL.push(frames[frames.length - 1]);
        }
        // 抵达安全退避点或受控触地后保持静止，补齐剩余秒级采样供趋势图对齐横轴
        const holdCoord = frames[frames.length - 1];
        const holdDist = +distance.toFixed(1);
        const holdBandDist = +bandDistance.toFixed(1);
        for (let remSec = Math.ceil(elapsed + 0.01); remSec <= horizon; remSec++) {
          secSamples.push({
            sec: remSec,
            dist: holdDist,
            bandDist: holdBandDist,
            band,
            coord: holdCoord
          });
        }
        break;
      }
    }

    return {
      pathLL,
      frames,
      secSamples,
      trackDistances,
      bandDistances,
      cap: +cap.toFixed(2),
      minTrackDist: +closest.toFixed(1),
      endTrackDist: +trackDistances[trackDistances.length - 1].toFixed(1),
      ttcRed,
      ttcNear,
      overlap,
      nearOverlap,
      reached,
      arrival,
      bands,
      saturation,
      respondAt,
      saturated: saturatedSteps > 0,
      saturationSeconds: +(saturatedSteps * DT).toFixed(1)
    };
  }

  return {
    horizon: HORIZON,
    step: DT,
    coreMeters: CORE,
    nearMeters: NEAR,
    llToXY,
    xyToLL,
    computeVcap,
    windVector,
    windVectorFromBearing,
    compassBearingFromAnyLogic,
    formatBearingText,
    stepKinematics,
    createJob, advanceRoute,
    nearestOnTrackDetailed,
    nearestOnTrack,
    distanceToTrack,
    buildFieldWorkRoute,
    simulate
  };
});
