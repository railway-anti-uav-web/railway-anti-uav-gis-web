// 第一轮一致性检查：直接运行浏览器使用的模拟模块，无需地图、网络或密钥。
const assert = require("node:assert/strict");
global.window = global;
global.ExerciseCore=require("../js/exercise_core.js");
global.PhysicsEngine=require("../js/physics_engine.js");
for (const file of ["geo_data", "candidate_fields_data", "realtime_world"]) {
  require("../js/" + file + ".js");
}
const world = createRealtimeWorld();
const frame = () => world.getViewFrame();

// 使用独立于航线生成器的射线奇偶法判点，再逐边检查整个航段有无越界。
function inside([x, y], polygon) {
  let hit = false;
  polygon.forEach(([a,b], i) => {
    const [c,d] = polygon[(i+1)%polygon.length];
    if ((b>y)!==(d>y) && x < a+(c-a)*(y-b)/(d-b)) hit = !hit;
  });
  return hit;
}
function side([a,b],[c,d],[x,y]) {
  return (c-a)*(y-b)-(d-b)*(x-a);
}
function checkPath(code, points) {
  const poly = world.getFieldByCode(code).coords;
  points.forEach((p,i) => {
    const q = points[(i+1)%points.length];
    assert(inside(p,poly), code+" 航点在田界外 "+i);
    poly.forEach((a,j) => {
      const b = poly[(j+1)%poly.length];
      assert(!(side(a,b,p)*side(a,b,q)<0 && side(p,q,a)*side(p,q,b)<0),code+" 航段穿出田界 "+i);
    });
  });
}
assert.equal(CANDIDATE_FIELDS.length,157);
for (const field of CANDIDATE_FIELDS) {
  const route = PhysicsEngine.buildFieldWorkRoute(field.coords,world.getExposedSectionsXY());
  assert(route.waypointsLL.length>=8 && route.waypointsLL.length%4===0);
  checkPath(field.code,route.waypointsLL);
}
for (const t of RAILWAY_GEO.aircraftTemplates.filter(t=>t.symbol==="sprayer")) {
  const actual=frame().targets.find(v=>v.id===t.id);
  checkPath(t.fieldCode,[t.start,...actual.waypointsLL]);
  checkPath(t.fieldCode,t.waypoints);
  checkPath(t.fieldCode,[t.start,t.waypoints[0]]);
}
console.log("157 块田闭合作业航线及预置植保航线通过");

// 四个场景里，台账与在飞机要双向对应，不能显示上一个场景的关联。
for (const [name,n] of [["busy",5],["clean",0],["normal",3],["gust",3]]) {
  world.loadScenario(name);
  const {plans,targets} = frame();
  assert.equal(plans.filter(p=>p.status==="作业中").length,n);
  for(const p of plans) {
    const t = targets.find(t=>t.planCode===p.shortCode);
    assert.equal(p.linkedTargetId,t?.id??null);
    assert.equal(p.status==="作业中",Boolean(t));
  }
}
const pending = () => frame().plans.find(p=>p.shortCode==="#P-04");
const id = pending().planId, initial = pending().timeWindow;
assert.match(pending().status,/预警/);
world.setWind({speed:3.2});
assert.equal(pending().status,"待飞");
assert(!world.requestReschedule(frame().plans[0].planId,"12:00","13:00"));
assert(world.requestReschedule(id,"12:00","13:00"));
world.setWind({speed:6.8});
assert.match(pending().status,/预警/);
assert.equal(pending().timeWindow,initial);
assert(world.resolveReschedule(id,false));
assert.equal(pending().timeWindow,initial);
assert(world.requestReschedule(id,"12:00","13:00"));
assert(world.resolveReschedule(id,true));
assert.equal(pending().timeWindow,"12:00–13:00");
assert.equal(pending().status,"已改期");
console.log("场景台账、动态风况、待回执、拒绝、改期通过");

// 按架次隔离，冻结原记录且不改变任何模拟飞行状态。
const src = world.cloneSnapshotForSandbox("B");
const note = {targetId:"B",flightId:src.flightId,sourceClock:src.sourceClock};
const read = ()=>frame().targets.map(t=>[t.id,t.lastObservation,t.disposition,t.risk]);
const before = read();
world.selectTarget("A");
assert(world.attachSandboxNote(note));
assert.equal(frame().selectedTargetId,"B");
assert.deepEqual(before,read());
assert(!world.attachSandboxNote({...note,targetId:"A"}));
world.seekHistorySnapshot(0);
assert(!world.attachSandboxNote(note));
world.exitReviewToLive();
world.toggleTargetSignal("B");
assert(!world.attachSandboxNote(note));
world.loadScenario("gust");
assert(!world.attachSandboxNote(note));
const oldFlight = world.cloneSnapshotForSandbox("B");
world.resumeTargetWork("B");
assert(!world.attachSandboxNote(oldFlight));
world.loadScenario("clean");
assert.equal(world.cloneSnapshotForSandbox("B"),null);
assert(!world.attachSandboxNote(note));
console.log("回传、异机、历史、失联、同名新架次、无目标检查通过");

const fieldNote = {kind:"field",fieldCode:"3-23",token:99};
assert(world.attachSandboxNote(fieldNote));
assert.equal(frame().fieldNote.fieldCode,"3-23");
assert.equal(frame().targets.length,0);
world.loadScenario("normal");
assert.equal(frame().fieldNote,null);
console.log("田块独立回传与重置通过");

// 运行导入与静态对照相互独立，监测时钟、原机和列车继续推进。
world.loadScenario("gust");
world.setPaused(true);
const field = world.getFieldByCode("2-31");
const route = PhysicsEngine.buildFieldWorkRoute(field.coords,world.getExposedSectionsXY());
const setup = {kind:"field",fieldCode:field.code,waypointsLL:route.waypointsLL,modelName:"T25",
  desiredSpeed:3,baseSpeed:9.2,ratedPayload:30,exitDesiredSpeed:4.6};
const trial = {kind:"field",fieldCode:field.code,windSpeed:3.2,windBearing:175,battery:35,payload:16,delaySec:6};
const baseline=frame();
const id2=world.importSandboxTarget(setup,trial);
const imported=()=>frame().targets.find(t=>t.id===id2);
assert.equal(frame().targets.length,baseline.targets.length+1);
assert.equal(frame().plans[0].linkedTargetId,id2);
assert.equal(frame().selectedTargetId,id2);
assert.equal(frame().paused,false);
assert.deepEqual(frame().wind,baseline.wind);
assert.deepEqual(imported().lastObservation.coord,route.startLL);
assert.deepEqual(imported().waypointsLL,route.waypointsLL);
const reference=createRealtimeWorld();
reference.stepSeconds(30);
world.stepSeconds(30);
assert.notDeepEqual(imported().lastObservation.coord,route.startLL);
assert.deepEqual(frame().trains,reference.getViewFrame().trains);
assert(frame().trains.length>0);
for(const t of reference.getViewFrame().targets) {
  assert.deepEqual(frame().targets.find(v=>v.id===t.id).lastObservation.coord,t.lastObservation.coord);
}
const snap=world.cloneSnapshotForSandbox(id2);
const settings={...trial,kind:"flight",flightId:snap.flightId,targetId:id2,battery:48};
const track=imported().observedTrail;
assert.equal(world.importSandboxTarget(snap,settings,true),id2);
assert.equal(frame().targets.length,5);
assert.deepEqual(imported().observedTrail,track);
assert.equal(imported().lastObservation.battery,48);
assert.equal(frame().wind.speed,3.2);
world.loadScenario("busy");
assert.equal(world.importSandboxTarget(snap,settings,true),null);
world.seekHistorySnapshot(0);
assert.equal(world.importSandboxTarget(setup,trial),null);
console.log("沙盘导入、原机参数同步、风场选择与多机列车连续运行通过");
