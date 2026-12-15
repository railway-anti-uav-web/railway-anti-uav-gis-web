// 固定原网页的四架次，记录连续 91 个整秒。脚本只输出与 Python 共用的模拟字段。
const {world, track, speed, bearing, events, readFrame} = require("./forecast_reference.cjs");
world.setAutomation("autoArrivals", false);
world.setAutomation("autoWeather", false);
const changes = [
  {at:30, action:"wind", speed:6.8, bearing:25},
  {at:40, action:"wind", speed:6.8, bearing:206},
  {at:68, action:"delay", delta:20}
];
const frames = [], forecasts = [], forecastAt = [];
// 网页创建时已分配过架次。仅扣除首轮统一偏移，后续编号变化仍要比较。
const first = Math.min(...world.getViewFrame().targets.map(t => t.flightId));
for (let at=0; at<=90; at++) {
  if (at) world.stepSeconds(1);
  for (const event of changes.filter(item => item.at === at)) {
    if (event.action === "wind") world.setWind({speed:event.speed, bearing:event.bearing});
    if (event.action === "delay") world.delayNextTrain(event.delta);
  }
  const f = world.getViewFrame(), predictions = readFrame();
  const wind = {speed:f.wind.speed, bearing:f.wind.bearing};
  const targets = [], estimates = [];
  for (const t of f.targets) {
    const {id, symbol, registered, lastObservation:obs} = t;
    const flightId = t.flightId - first + 1;
    // 未报备目标的模拟资源留在 job 中，公开观测的空值不能替代这些估计值。
    targets.push({id, flightId, symbol, position:obs.positionXY, waypointIndex:obs.waypointIndex,
      phase:obs.job.phase, wait:obs.job.wait, battery:obs.job.battery, payload:obs.job.payload});
    estimates.push({id, flightId, registered, resourceSource:registered?"simulation":"assumed", ...predictions[id]});
  }
  frames.push({worldSec:f.worldSec, clock:f.clock, wind, targets, trains:f.trains, timetable:f.timetable});
  forecasts.push({sourceSec:f.worldSec, wind, targets:estimates});
  forecastAt.push(at);
}
process.stdout.write(JSON.stringify({input:{seconds:90, wind:{speed,bearing},track,
  events:[...events,...changes],forecastAt}, result:{frames, forecasts}}));
