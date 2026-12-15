// 让原网页时钟真实推进平风场景，导出 A、D 架次和列车的逐秒结果，供 Python 检查。
// 只传递本测试使用的作业初值、线路几何与模拟状态，不复制整份地图配置或飞手档案。
global.window = global;
global.ExerciseCore = require("../js/exercise_core");
global.PhysicsEngine = require("../js/physics_engine");
for (const file of ["geo_data", "candidate_fields_data", "realtime_world"]) require("../js/" + file);
const world = createRealtimeWorld();
world.loadScenario("normal");
const ids = ["A", "D"];
const {westExposedLine, tunnelExemptLine, exposedRailwayLine} = RAILWAY_GEO;
const track = {westExposedLine, tunnelExemptLine, exposedRailwayLine};
const wind = {speed: world.getViewFrame().wind.speed, bearing: world.getViewFrame().wind.bearing};
const events = ids.map(id => {
  const s = world.cloneSnapshotForSandbox(id);
  return {at:0, action:"join", id, home:PhysicsEngine.llToXY(s.startCoord),
    work:{symbol:s.symbol, points:s.waypointsLL.map(PhysicsEngine.llToXY), battery:s.battery,
      payload:s.payload, baseSpeed:s.baseSpeed, ratedPayload:s.ratedPayload, speed:s.desiredSpeed}};
});

// 在每个整秒观察结束后送入用户输入，后续物理步才按新风况移动。
const changes = [
  {at:20, action:"delay", delta:20},
  {at:30, action:"wind", speed:6.8, bearing:206},
  {at:50, action:"wind", speed:6.8, bearing:25},
  {at:65, action:"wind", speed:0, bearing:25},
  {at:92, action:"dispatch"}
];
events.push(...changes);
const frames = [];
const seconds = 210;
for(let t=0;t<=seconds;t++){
  if(t) world.stepSeconds(1);
  for(const change of changes.filter(e => e.at === t)){
    if(change.action==="wind") world.setWind({speed:change.speed,bearing:change.bearing});
    if(change.action==="delay") world.delayNextTrain(change.delta);
    if(change.action==="dispatch") world.dispatchTrainNow();
  }
  const {worldSec, clock, wind, targets, trains, timetable} = world.getViewFrame();
  const selected = ids.map(id=>{
    const target = targets.find(item=>item.id===id);
    const obs = target.lastObservation;
    return {id,symbol:target.symbol,position:obs.positionXY,waypointIndex:obs.waypointIndex,phase:obs.job.phase,
            battery:obs.battery,payload:obs.payload, wait:obs.job.wait,flightId:target.flightId};
  });
  frames.push({worldSec,clock,wind:{speed:wind.speed,bearing:wind.bearing},targets:selected,trains,timetable});
}
process.stdout.write(JSON.stringify({input:{seconds,track,wind,events},frames}));
