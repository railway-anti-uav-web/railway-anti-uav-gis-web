// 只复现飞手自愿回应的模拟输入。使用原网页位置和自主作业计算作为对照，逐秒取证。
global.window = global;
global.ExerciseCore = require("../js/exercise_core");
global.PhysicsEngine = require("../js/physics_engine");
for (const file of ["geo_data","candidate_fields_data","realtime_world"]) require("../js/" + file);
const w = createRealtimeWorld();
w.loadScenario("gust");
w.setAutoPilotResponse(false);
w.setAutoEscalate(false);
const {westExposedLine,tunnelExemptLine,exposedRailwayLine} = RAILWAY_GEO;
const s = w.cloneSnapshotForSandbox("B");
const {speed,bearing} = w.getViewFrame().wind;
const task = {symbol:s.symbol,points:s.waypointsLL.map(PhysicsEngine.llToXY),speed:s.desiredSpeed,
              battery:s.battery,payload:s.payload,baseSpeed:s.baseSpeed,ratedPayload:s.ratedPayload};
const key = {id:"B",flightId:1};
const events = [
  {at:0,action:"join",id:"B",home:PhysicsEngine.llToXY(s.startCoord),work:task},
  {at:60,action:"notice",...key}, {at:62,action:"ack",...key},
  {at:64,action:"turn",...key,goal:PhysicsEngine.llToXY(s.guideTargetLL),speed:s.exitDesiredSpeed},
  {at:75,action:"wind",speed:0,bearing:206}
];
const forecastAt = [60,62,64,67,75,76,80,109];
const input = {seconds:110,wind:{speed,bearing},track:{westExposedLine,tunnelExemptLine,exposedRailwayLine},
               events,forecastAt};
const plan = w.addFlightPlan({fieldCode:w.getViewFrame().plans[0].fieldCode,
                              timeWindow:"08:16–08:17",launchNow:false});
const frames = [], forecasts = [];
let originalPlan;
for(let t=0;t<=input.seconds;t++) {
  if(t)w.stepSeconds(1);
  if(t===60)w.sendOperatorNotice("B",true);
  if(t===62)w.triggerPilotAck("B");
  if(t===64)w.triggerPilotTurnAway("B");
  if(t===75)w.setWind({speed:0,bearing:206});
  if(t===61){
    const row=w.getViewFrame().plans.find(p=>p.planId===plan.planId);
    originalPlan={status:row.status,linkedTargetId:row.linkedTargetId};
  }
  if(t<60)continue;
  const b=w.getViewFrame().targets.find(item=>item.id==="B");
  if(!b) {
    frames.push(null);
    if(forecastAt.includes(t)) forecasts.push(null);
    continue;
  }
  const obs=b.lastObservation, d=b.disposition;
  frames.push({position:obs.positionXY,mode:obs.mode,battery:obs.battery,payload:obs.payload,
               stage:d.stage,recedingStreak:d.recedingStreak,railDist:obs.railDist});
  if(forecastAt.includes(t)){
    const {ttc100,ttc30,minDist,secSamples,trendState,trainConflict}=b.prediction;
    forecasts.push({ttc100,ttc30,minDist,secSamples,trendState,trainConflict,rank:b.risk.rank});
  }
}
process.stdout.write(JSON.stringify({input,frames,forecasts,originalPlan}));
