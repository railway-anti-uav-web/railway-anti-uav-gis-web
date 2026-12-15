// 为 test_phase3.py 生成第三阶段的对照值。只调用原来的 JS 函数，避免在测试里复制算法。
const core = require("../js/exercise_core");
const {run} = require("../backend/model.cjs");
const input = JSON.parse(require("node:fs").readFileSync(0, "utf8"));

// 初始化网页本身的演练时钟。只把轨道三段折线送给 Python，不导出整个地图配置。
global.window = global;
global.ExerciseCore = core;
global.PhysicsEngine = require("../js/physics_engine");
for (const name of ["geo_data", "candidate_fields_data", "realtime_world"]) require("../js/" + name);
const {westExposedLine, tunnelExemptLine, exposedRailwayLine} = RAILWAY_GEO;
const track = {westExposedLine, tunnelExemptLine, exposedRailwayLine};

function replay({seconds, events}) {
  // 每个用例从全新队列开始。先推进这一秒，再处理按钮操作，最后取同一时刻的快照。
  const w = createRealtimeWorld();
  w.loadScenario("normal");
  const frames = [];
  for (let t = 0; t <= seconds; t++) {
    if (t) w.stepSeconds(1);
    for (const e of events.filter(e => e.at === t)) {
      if (e.action === "delay") w.delayNextTrain(e.delta);
      else if (e.action === "dispatch") w.dispatchTrainNow();
      else if (e.action === "restrict") w.notifyRailDuty("A");
      else throw Error("未知列车事件");
    }
    const {worldSec, trains, timetable} = w.getViewFrame();
    frames.push({worldSec, trains, timetable});
  }
  return frames;
}

function receipts({manual, accepted, wind}) {
  // 记录提交前、回执前的台账，避开页面临时拼装的 advice 字段。
  const w = createRealtimeWorld();
  w.loadScenario("gust");
  const snapshot = () => {
    const {plans, wind, clock} = w.getViewFrame();
    const rows = plans.map(({advice, ...p}) => p);
    return {plans: rows, plan: rows.find(p => p.shortCode === "#P-04"), clock, wind: wind.speed};
  };
  const initial = snapshot();
  const tip = core.advise(initial);
  const start = manual ? "12:00" : tip.from;
  const end = manual ? "13:00" : tip.to;
  const id = initial.plan.planId;
  const ok = w.requestReschedule(id, start, end);
  const pending = snapshot().plan;
  if (wind !== undefined) w.setWind({speed: wind});
  const before = snapshot();
  const done = w.resolveReschedule(id, accepted);
  return [
    {input: {...initial, action: "request", start, end}, expected: {ok, plan: pending}},
    {input: {...before, action: "resolve", accepted}, expected: {ok: done, plan: snapshot().plan}}
  ];
}

// 直接对照 Node 的输入校验和返回结果，列车队列则调用页面抽出的公共函数。
process.stdout.write(JSON.stringify({
  risks: input.risks.map(input => run({operation: "classify", input})),
  tips: input.tips.map(input => run({operation: "advise", input})),
  queues: input.queues.map(({runs, now, length, gap}) => core.sequenceTrains(runs, now, length, gap)),
  track, frames: input.runs.map(replay), changes: input.changes.map(receipts)
}));
