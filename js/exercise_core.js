// 浏览器与 Node 共用的离线演练模型。输入为模拟数据，所有时间均按同一演练时钟计算。
(function (root) {
  "use strict";

  // 保留队列次序。比较进段点与出段点的时间差，分段匀速时两端有序即可保证中途不交叉。
  function sequenceTrains(runs, now, length, gap = 12) {
    const result = runs.map(run => ({...run}));
    for (let i = 1; i < result.length; i++) {
      const lead = result[i-1], rear = result[i];
      const exit = lead.entrySec + length / lead.speedMps;
      if (exit < now) continue;
      if (rear.entrySec <= now) {
        // 已经在途的后车原地变速。用等效起算时刻保持当前里程连续。
        if (rear.speedMps > lead.speedMps) {
          const position = (now - rear.entrySec) * rear.speedMps;
          rear.actualEntry ??= rear.entrySec;
          rear.speedMps = lead.speedMps;
          rear.speedKmh = lead.speedKmh;
          rear.entrySec = now - position / rear.speedMps;
        }
      } else {
        rear.entrySec = Math.max(rear.entrySec, (lead.actualEntry ?? lead.entrySec) + gap,
          exit + gap - length / rear.speedMps);
      }
    }
    return result;
  }

  // 班次时刻与作业计划均限定在当天，半开区间允许首尾相接。
  function minute(value) {
    if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(value)) return NaN;
    return Number(value.slice(0,2))*60 + Number(value.slice(3));
  }
  // 把日内分钟数格式化成页面上的时间。
  function clock(m) {
    return String(Math.floor(m/60)).padStart(2,"0")+":"+String(m%60).padStart(2,"0");
  }
  // 同时接受表单手填的短横线和既有台账的连接号。
  function interval(value) {
    return (value || "").split(/[–-]/).map(minute);
  }

  // 演练用分时天气，随当前风速更新。降雨、风速变化均为样例假设，可由调用方替换整张表。
  function weatherSlots(now, wind) {
    const bands = [[60,0,false],[120,-1,true],[240,-2,false],[330,1,false],[Infinity,-3,false]];
    const slots=[];
    for(let t=now;t<1080;t+=10) {
      const [,delta,rain]=bands.find(([until])=>t-now<until);
      slots.push({start:t,end:Math.min(t+10,1080),wind:+Math.max(0,wind+delta).toFixed(1),rain});
    }
    return slots;
  }

  // 汇总整个作业窗口的峰值与降雨，缺数据按待复核处理。
  function inspectWindow(plan, plans, slots, start, end) {
    let peak=0, rain=false, covered=start;
    for(const slot of slots) {
      if(slot.start>=end || slot.end<=start) continue;
      if(slot.start>covered || !Number.isFinite(slot.wind) || typeof slot.rain!=="boolean") break;
      peak=Math.max(peak,slot.wind);
      rain ||= slot.rain;
      covered=Math.max(covered,slot.end);
    }
    const busy=plans.some(p=>p.planId!==plan.planId && p.status!=="已完成" &&
      ((p.fieldCode && p.fieldCode===plan.fieldCode) || (p.pilotName && p.pilotName===plan.pilotName)) &&
      [p.timeWindow,p.pendingWindow].some(value=>{
        const [a,b]=interval(value);
        return a<end && start<b;
      }));
    const reasons=[];
    if(covered<end) reasons.push("时段天气不完整");
    if(peak>plan.windLimit) reasons.push("峰值风速 "+peak+" m/s 超过 "+plan.windLimit+" m/s");
    if(rain) reasons.push("有模拟降雨");
    if(busy) reasons.push("同飞手或同地块已占用");
    return {peak,rain,busy,reasons};
  }

  // 只给出建议，保留原时长，按整十分钟查找首个满足全部条件的更晚时段。
  function advise({plan,plans,clock:time,wind,slots}) {
    const now=minute(time.slice(0,5));
    const [start,end]=interval(plan.timeWindow), duration=end-start;
    if(!Number.isFinite(now+duration) || duration<=0 || !Number.isFinite(plan.windLimit) ||
       (!slots && !Number.isFinite(wind))) return {message:"计划或天气资料不足，需复核"};
    const weather=slots ?? weatherSlots(now,wind);
    const original=inspectWindow(plan,plans,weather,start,end);
    if(!original.reasons.length) return {message:"原时段符合演练条件，建议保留",original};
    const message=original.reasons.join("、");
    for(let t=Math.ceil((Math.max(now,start)+1)/10)*10;t+duration<=1080;t+=10) {
      const check=inspectWindow(plan,plans,weather,t,t+duration);
      if(!check.reasons.length) return {message,original,from:clock(t),to:clock(t+duration),peak:check.peak,duration};
    }
    return {message:message+"。今日 18:00 前无合适时段，需人工复核",original};
  }

  // 既有四级演练规则与解释，独立于界面、地图和仿真时钟。
  function classify({pred,disp,registered,isControlledLanded,isForcedLanded,isSignalLost,lostDuration,sectionName}) {
    let levelKey = "normal";
    let levelText = "常态";
    let rank = 1;
    const reasons = [];

    // 1. 判定风险等级与结构化依据（四档风险：常态 / 关注 / 警戒 / 高危）
    if (isControlledLanded) {
      levelKey = "normal";
      levelText = "常态";
      rank = 1;
      reasons.push(`已通过柔性管控平稳降落停机（距${sectionName} ${pred.currentDist} m），驱离信号已即时降级关闭`);
    } else if (isForcedLanded) {
      levelKey = pred.currentDist <= 100 ? "warn" : "watch";
      levelText = pred.currentDist <= 100 ? "警戒" : "关注";
      rank = pred.currentDist <= 100 ? 3 : 2;
      reasons.push(`强风越界或低电触发保护，已原地迫降停桨（距${sectionName} ${pred.currentDist} m，待飞手回收至田头）`);
    } else if (isSignalLost && (pred.currentDist <= 135 || pred.ttc100 !== null)) {
      levelKey = "high";
      levelText = "高危";
      rank = 4;
      reasons.push(`遥测/探测信号已中断 ${lostDuration.toFixed(0)} 秒，中断前距${sectionName}仅 ${pred.currentDist} m`);
    } else if (pred.ttc30 !== null) {
      levelKey = "high";
      levelText = "高危";
      rank = 4;
      reasons.push(
        pred.ttc30 === 0
          ? `当前已进入${sectionName} 30 m 核心区（距轨 ${pred.currentDist} m）`
          : `预测 ${pred.ttc30.toFixed(1)} 秒后进入${sectionName} 30 m 核心区`
      );
    } else if (pred.trainConflict) {
      levelKey = "high";
      levelText = "高危";
      rank = 4;
      reasons.push(
        pred.ttc100 === 0
          ? `处于 100 m 近轨带内，且 +${pred.trainConflict.atOffsetSec}s 与 ${pred.trainConflict.trainCode} 次列车在${pred.trainConflict.sectionName}时空交叠`
          : `预测 ${pred.ttc100.toFixed(1)} 秒进入 100 m 近轨带，与 ${pred.trainConflict.trainCode} 次列车通过${pred.trainConflict.sectionName}时段交叠`
      );
    } else if (pred.ttc100 !== null) {
      levelKey = "warn";
      levelText = "警戒";
      rank = 3;
      reasons.push(
        pred.ttc100 === 0
          ? `当前位于${sectionName} 100 m 近轨带内（距轨 ${pred.currentDist} m）`
          : `预测 ${pred.ttc100.toFixed(1)} 秒后进入${sectionName} 100 m 近轨带（最近 ${pred.minDist} m）`
      );
    } else if (isSignalLost) {
      levelKey = "warn";
      levelText = "警戒";
      rank = 3;
      reasons.push(`探测信号中断 ${lostDuration.toFixed(0)} 秒，状态待复核（最后观测距轨 ${pred.currentDist} m）`);
    } else if (!registered && disp.stage !== "cleared") {
      // 未报备目标若已飞至 500 m 以外且正在远离铁路，则降级为常态，仅保留身份待核验说明
      if (pred.currentDist > 500 && pred.closingRateMps <= -0.05) {
        levelKey = "normal";
        levelText = "常态";
        rank = 1;
        reasons.push(`身份待核验，但已远离至 ${pred.currentDist} m 外且持续远离铁路，无近轨威胁`);
      } else {
        levelKey = "watch";
        levelText = "关注";
        rank = 2;
        reasons.push(`未匹配到 UOM 报备计划，当前距${sectionName} ${pred.currentDist} m（${pred.trendState}）`);
      }
    } else if (pred.saturated && pred.closingRateMps > 0.14) {
      levelKey = "watch";
      levelText = "关注";
      rank = 2;
      reasons.push(`预测抗风补偿达空速上限（${pred.cap} m/s），正以 ${pred.closingRateMps} m/s 向铁路侧漂移`);
    } else if (disp.stage !== "idle" && disp.stage !== "cleared") {
      levelKey = "watch";
      levelText = "关注";
      rank = 2;
      reasons.push(`处置核销进行中（连续远离观测 ${disp.recedingStreak}/3 次，当前距轨 ${pred.currentDist} m）`);
    } else {
      levelKey = "normal";
      levelText = "常态";
      rank = 1;
      reasons.push(`距${sectionName} ${pred.currentDist} m，未来 60 秒预测最近距轨 ${pred.minDist} m，无入带风险`);
    }

    return {levelKey,levelText,rank,reasons};
  }

  const api={sequenceTrains,advise,inspectWindow,minute,weatherSlots,classify};
  if(typeof module==="object" && module.exports) module.exports=api;
  else root.ExerciseCore=api;
})(globalThis);
