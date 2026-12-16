// 直接运行 file 版的世界，导出可独立复算的位置、风场、计划和入场目标。
global.window=global;global.ExerciseCore=require('../js/exercise_core');global.PhysicsEngine=require('../js/physics_engine');for(const file of ['geo_data','candidate_fields_data','realtime_world'])require('../js/'+file);let w=createRealtimeWorld();w.loadScenario('gust');
function frame() {
  const f=w.getViewFrame();
  return {sec:f.worldSec,wind:[f.wind.speed,f.wind.bearing],
    plans:f.plans.map(r=>[r.planId,r.status,r.linkedTargetId]),
    targets:Object.fromEntries(f.targets.map(t=>[t.id,{
      field:t.fieldCode, coord:t.lastObservation.coord, path:t.prediction.pathLL,rank:t.risk.rank,
      distance:[t.prediction.currentDist,t.prediction.minDist,t.prediction.ttc100,t.prediction.ttc30]
    }]))};
}
// 四个预置场景和三种机型均使用相同数据源。
const scenes = ["normal","busy","clean","gust"].map(s=>{w.loadScenario(s);return frame()});
w.setAutomation("autoArrivals",true);
const timeline=[30,40,45,68,90].map(sec=>{w.stepSeconds(sec-w.getViewFrame().worldSec);return frame()});
const field=CANDIDATE_FIELDS.find(f=>f.code==="3-23");
const center=[0,1].map(i=>field.coords.reduce((n,p)=>n+p[i]/field.coords.length,0));
const spawn=[];
for(const category of ["sprayer","camera","cargo"]) {
  for(const intent of ["field_work","toward_rail"]) {
    for(const coord of [center,[31.27,115.21]]) {
      w.loadScenario("clean");
      const input={category,intent,coord};
      w.spawnExternalTarget(input);
      const initial=frame();
      w.stepSeconds(8);
      spawn.push({input,initial,after:frame()});
    }
  }
}
// 只检验普通作业的自动保护，保持飞手响应关闭。
w.loadScenario("gust");
w.setAutomation("autoArrivals",false);
w.setWind({speed:18,bearing:206});
const recovery=[20,21,28,29,32].map(sec=>{
  w.stepSeconds(sec-w.getViewFrame().worldSec);
  const t=w.getViewFrame().targets.find(t=>t.id==="B");
  return [sec,t.lastObservation.mode,t.lastObservation.coord,t.lastObservation.battery,t.risk.rank];
});
console.log(JSON.stringify({scenes,timeline,spawn,recovery}));
