// 仅作回归对照。用仓库原 JS 计算样例，避免把 Python 输出当作自己的验证依据。
const fs = require("node:fs");
const engine = require("../js/physics_engine.js");
const core = require("../js/exercise_core.js");
const {run} = require("../backend/model.cjs");

// 提取普通作业内部步进状态；整秒结果另由旧版原始 work 入口直接产生。
function trace(input) {
  const {symbol, points, battery, payload, baseSpeed, ratedPayload, speed, wind, seconds} = input;
  let position = points[0], waypointIndex = 0;
  const job = engine.createJob(symbol, position, battery, payload, baseSpeed, ratedPayload);
  const steps = [];
  for (let tick = 1; tick <= seconds * 10; tick++) {
    const m = engine.advanceRoute({job, position, waypointIndex, waypoints:points,
      desiredSpeed:speed, wind, dt:engine.step});
    position=m.position;
    waypointIndex=m.waypointIndex;
    steps.push([position.x,position.y,waypointIndex,job.phase,job.wait,job.battery,job.payload,
      m.groundVelocity.x,m.groundVelocity.y,m.groundSpeed,m.saturated,!!job.restarted]);
    if(job.phase==="落地") break;
  }
  return {steps,frames:run({operation:"work",input})};
}

// 测试使用标准输入输出，不接收路径或执行外部命令。
const samples=JSON.parse(fs.readFileSync(0,"utf8"));
console.log(JSON.stringify({
  work:samples.work.map(trace),
  caps:samples.caps.map(p=>engine.computeVcap(...p)),
  winds:samples.winds.map(p=>engine.windVectorFromBearing(...p)),
  angles:samples.angles.map(v=>engine.compassBearingFromAnyLogic(v)),
  slots:samples.slots.map(p=>core.weatherSlots(...p))
}));
