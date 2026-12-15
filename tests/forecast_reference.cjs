// 从原网页读取普通作业的实际预测。只取本阶段要对照的几何、作业和分级字段。
global.window = global;
global.ExerciseCore = require("../js/exercise_core");
global.PhysicsEngine = require("../js/physics_engine");
for (const file of ["geo_data", "candidate_fields_data", "realtime_world"]) require("../js/" + file);

const world = createRealtimeWorld();
world.loadScenario("gust");
const {westExposedLine, tunnelExemptLine, exposedRailwayLine} = RAILWAY_GEO;
const track = {westExposedLine, tunnelExemptLine, exposedRailwayLine};
const {speed, bearing} = world.getViewFrame().wind;
const events = ["A","B","C","D"].map(id => {
  const s = world.cloneSnapshotForSandbox(id);
  return {action:"join", at:0, id, registered:s.registered, home: PhysicsEngine.llToXY(s.startCoord),
    work:{symbol:s.symbol, points:s.waypointsLL.map(PhysicsEngine.llToXY), battery:s.battery,
      payload:s.payload, baseSpeed:s.baseSpeed, ratedPayload:s.ratedPayload, speed:s.desiredSpeed}};
});

// 分级只比对原规则的等级与第一条判定理由。后续页面追加的文字未迁入该函数。
function readFrame() {
  const fields = ["computedAtSec","obsSec","cap","pathLL","secSamples","tickMarkers","currentDist",
    "minDist","minDistAtSec","endDist","ttc100","ttc30","closingRateMps","trendState","saturated",
    "saturationSec","trainWindow","trainConflict"];
  const targets = {};
  for(const t of world.getViewFrame().targets) {
    if(!events.some(e => e.id === t.id)) continue;
    const {levelKey,levelText,rank,reasons} = t.risk;
    targets[t.id] = {prediction:Object.fromEntries(fields.map(k => [k,t.prediction[k]])),
      risk:{levelKey,levelText,rank,reasons:reasons.slice(0,1)}};
  }
  return targets;
}

// 单独执行时保留第 4.3 阶段的取样流程。整场对照在独立 Node 进程中复用同一初始化。
module.exports = {world, track, speed, bearing, events, readFrame};
if (require.main === module) {
  const forecastAt = [0,1,20,29,30,31,60];
  const expected = [];
  let changed;
  for (let t=0;t<=60;t++) {
    if(t) world.stepSeconds(1);
    if(t===30) {
      world.setWind({speed:6.8,bearing:25});
      changed = readFrame();
      world.setWind({speed:6.8,bearing:206});
    }
    if(forecastAt.includes(t)) expected.push(readFrame());
  }
  process.stdout.write(JSON.stringify({input:{seconds:60,wind:{speed,bearing},events,track,forecastAt},
    expected,changed}));
}
