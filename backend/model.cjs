// 离线模型进程。只读标准输入，每行一项 JSON 演练请求，输出一行对应结果。
// 不监听端口，不接收外部控制指令，不依赖网页、静态地图或天地图密钥。
const readline = require("node:readline");
const core = require("../js/exercise_core");
const engine = require("../js/physics_engine");

// 按 operation 选择改期建议、风险评估或作业轨迹计算，并检查该操作所需的输入字段。
function run({operation, input}) {
  if(!input || typeof input!=="object") throw Error("缺少输入");
  if(operation==="advise") {
    if(!input.plan?.planId || !Array.isArray(input.plans) || typeof input.clock!=="string")
      throw Error("需要计划编号、计划表及演练时钟");
    return core.advise(input);
  }
  if(operation==="classify") {
    const p=input.pred;
    if(!p || ![p.currentDist,p.minDist,p.closingRateMps].every(Number.isFinite) ||
       ![p.ttc30,p.ttc100].every(t=>t===null || (Number.isFinite(t) && t>=0 && t<=60)) ||
       (p.trainConflict && p.ttc100===null) || !input.disp?.stage ||
       typeof input.registered!=="boolean" || !input.sectionName ||
       [input.isSignalLost,input.isControlledLanded,input.isForcedLanded].some(v=>typeof v!=="boolean") ||
       (input.isSignalLost && !Number.isFinite(input.lostDuration))) throw Error("评估字段缺失或时间不一致");
    return core.classify(input);
  }
  if(operation==="work") {
    const {symbol,points,battery,payload,baseSpeed,ratedPayload,speed,wind,seconds}=input;
    if(!["sprayer","camera","cargo"].includes(symbol) || !Array.isArray(points) || points.length<2 ||
       points.length>200 || !points.every(p=>Number.isFinite(p?.x)&&Number.isFinite(p?.y)) ||
       ![battery,payload,baseSpeed,ratedPayload,speed,wind?.x,wind?.y].every(Number.isFinite) ||
       !Number.isInteger(seconds) || seconds<1 || seconds>600 || battery<0 || battery>100 ||
       payload<0 || payload>ratedPayload || Math.min(speed,ratedPayload,baseSpeed)<=0)
      throw Error("作业输入有误，需提供米制航点、机型参数、风矢量与 1–600 秒时长");
    // 复用与网页相同的分步作业模型，仅返回整秒状态。
    let position=points[0], waypointIndex=0;
    const job=engine.createJob(symbol,position,battery,payload,baseSpeed,ratedPayload);
    const frames=[];
    for(let i=1;i<=seconds/engine.step;i++) {
      ({position,waypointIndex}=engine.advanceRoute({
        position,waypoints:points,waypointIndex,job,desiredSpeed:speed,wind,dt:engine.step
      }));
      if(i%10===0) frames.push({second:i/10,position,phase:job.phase,battery:job.battery,payload:job.payload});
      if(job.phase==="落地") break;
    }
    return frames;
  }
  throw Error("未知演练操作");
}

// 各请求相互独立，错误不会中断后续批次。
if(require.main===module) {
  const lines=readline.createInterface({input:process.stdin,crlfDelay:Infinity});
  lines.on("line",line=>{
    if(!line.trim()) return;
    try {
      console.log(JSON.stringify({ok:true,result:run(JSON.parse(line))}));
    } catch(error) {
      console.log(JSON.stringify({ok:false,error:error.message}));
    }
  });
}
module.exports={run};
