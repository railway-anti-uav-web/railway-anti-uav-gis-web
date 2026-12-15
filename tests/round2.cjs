// 第二轮回归。全部数据均为本地演练样本，运行不需要天地图或其他联网服务。
const assert=require("node:assert/strict");
const core=require("../js/exercise_core");
const engine=require("../js/physics_engine");
// 标准输入样例与网页调用共享同一套函数。
const {run}=require("../backend/model.cjs");
const inputs=require("node:fs").readFileSync(require.resolve("../backend/example.jsonl"),"utf8").trim().split("\n").map(line=>JSON.parse(line));
assert.equal(run(inputs[0]).from,"10:20");
assert.equal(run(inputs[1]).rank,1);
assert.equal(run(inputs[2])[1].position.x.toFixed(1),"6.0");
assert.throws(()=>run({operation:"classify",input:{}}));

// 模型应能在没有 window、DOM、地图的 Node 进程中独立运行。
const plan={planId:"a",timeWindow:"08:40–10:10",pilotName:"甲",fieldCode:"田一",windLimit:6};
const args={plan,plans:[plan],clock:"08:15:00",wind:6.8};
const base=core.advise(args);
assert.deepEqual([base.from,base.to,base.peak],["10:20","11:50",4.8]);
assert.equal(core.advise({...args,wind:12}).from,undefined);
assert.equal(core.advise({...args,slots:[{start:495,end:1080,wind:2,rain:false}]}).from,undefined);
for(const conflict of [{pilotName:"甲"},{fieldCode:"田一"}]){
  const next=core.advise({...args,plans:[plan,{planId:"b",timeWindow:"10:20–10:30",...conflict}]});
  assert.equal(next.from,"10:30");
}
assert.equal(core.classify({pred:{currentDist:125,ttc30:null,ttc100:5,minDist:90},disp:{stage:"idle"},sectionName:"演练段",registered:true}).rank,3);
assert.equal(engine.computeVcap(21,18,9,30).toFixed(2),"6.20");
console.log("模型独立加载、风雨、资源冲突、无可用窗口及四级规则通过");

// 构造前车慢后车快的回归用例，检验两个端点及区间内任一秒车序。
const runs=[{code:"G1748",entrySec:0,speedMps:120/3.6,speedKmh:120},
            {code:"D3062",entrySec:15,speedMps:235/3.6,speedKmh:235}];
const adjusted=core.sequenceTrains(runs,0,5000);
assert(adjusted[1].entrySec>runs[1].entrySec);
const pos=(r,t)=>(t-r.entrySec)*r.speedMps;
for(let t=0;t<=150;t++) assert(pos(adjusted[0],t)>pos(adjusted[1],t));
const active=core.sequenceTrains(runs,20,5000);
assert.equal(active[1].speedKmh,120);
assert(Math.abs(pos(active[1],20)-pos(runs[1],20))<1e-6);
console.log("G1748 / D3062 未进段联动及已进段变速里程连续通过");

// 加载旧页面使用的世界时钟并直接验证交互结果。
global.window=global;
global.ExerciseCore=core;
global.PhysicsEngine=engine;
for(const f of ["geo_data","candidate_fields_data","realtime_world"]) require("../js/"+f);
const w=createRealtimeWorld(),view=()=>w.getViewFrame(),plane=id=>view().targets.find(t=>t.id===id);
const times=()=>view().timetable.map(r=>r.entrySec);
// 按截图车次直接核对走廊队列，先跑到第三班车进段前。
w.loadScenario("normal");
w.stepSeconds(170);
assert.deepEqual(view().timetable.map(t=>t.code),["G1748","D3062","G1754"]);
w.notifyRailDuty("A");
assert.deepEqual(times(),[220,305,390]);
w.stepSeconds(140);
const pair=view().trains;
assert.deepEqual(pair.map(t=>t.speedKmh),[120,235]);
assert(pair[0].chainageMeters>pair[1].chainageMeters);
console.log("实景底图模拟时钟 08:20:10 两车里程",pair.map(t=>[t.code,t.chainageMeters]));
w.loadScenario("gust");
const original=times();
w.delayNextTrain(20);
assert.deepEqual(times(),original.map(t=>t+20));
w.notifyRailDuty("B");
assert.deepEqual(times(),original.map(t=>t+52));
w.stepSeconds(78);
const location=view().trains[0].chainageMeters;
w.delayNextTrain(20);
assert.equal(view().trains[0].chainageMeters,location);
w.notifyRailDuty("A");
assert.equal(view().trains[0].chainageMeters,location);
w.dispatchTrainNow();
w.dispatchTrainNow();
let overlaps=0;
for(let i=0;i<240;i++){
  w.stepSeconds(1);
  const trains=view().trains.filter(t=>!t.approaching);
  for(let j=1;j<trains.length;j++){
    overlaps++;
    assert(trains[j-1].chainageMeters>trains[j].chainageMeters,"后车追越");
  }
}
assert(overlaps>0);
console.log("连续 240 秒复核通过，同段车序检查 "+overlaps+" 次");

// 飞手未回复时保持原计划，天气恶化后过期建议不得生效。
w.loadScenario("gust");
const p=()=>view().plans.find(a=>a.shortCode==="#P-04");
const id=p().planId;
assert(w.requestReschedule(id,base.from,base.to));
assert.equal(p().timeWindow,plan.timeWindow);
w.setWind({speed:12});
assert.equal(w.resolveReschedule(id,true),false);
assert.equal(p().timeWindow,plan.timeWindow);
assert(!p().pendingWindow);
w.setWind({speed:6.8});
assert(w.requestReschedule(id,p().advice.from,p().advice.to));
assert(w.resolveReschedule(id,true));
assert.equal(p().timeWindow,"10:20–11:50");
console.log("建议等待、天气变化失效、确认改期通过");

// 跟踪真实仿真步，在多个预测调用后核对持续消耗、自动进场、卸货返程和正常退出。
w.loadScenario("gust");
w.setWind({speed:0});
w.setAutomation("autoArrivals",true);
w.stepSeconds(10);
assert(Math.abs(plane("A").lastObservation.payload-11.85)<1e-6);
assert(Math.abs(plane("A").lastObservation.battery-77.82)<1e-6);
assert.equal(plane("C").lastObservation.battery,null);
w.stepSeconds(50);
assert.equal(plane("D").lastObservation.payload,0);
assert(plane("E"));
w.stepSeconds(90);
assert.equal(plane("D").lastObservation.payload,22);
assert(view().events.some(e=>e.title.includes("旅拍结束")));
assert(view().events.some(e=>e.type==="risk"));
w.setAutomation("autoWeather",true);
w.stepSeconds(30);
assert.equal(view().wind.speed,4.2);
const trail=plane("A").observedTrail;
w.setWind({speed:3.5,bearing:180});
assert.deepEqual(plane("A").observedTrail,trail);
assert.equal(view().autoWeather,false);
w.stepSeconds(30);
assert.equal(view().wind.speed,3.5);
console.log("持续消耗、旅拍进出、载荷变化、自动风、手动接管和历史不变通过");

// 空药液的短航线应回到本架次起点并完成一次补给。
const home={x:0,y:0},job=engine.createJob("sprayer",home,50,0.01,9,30);
let position=home,index=0;
for(let i=0;i<200 && !job.restarted;i++){
  const next=engine.advanceRoute({job,position,waypointIndex:index,waypoints:[home,{x:9,y:0}],
    desiredSpeed:2,wind:home,cap:7,dt:0.1});
  index=next.waypointIndex;
  position=next.position;
}
assert(job.restarted && job.battery===88 && position.x<0.25);
console.log("植保机作业返航补给通过");
