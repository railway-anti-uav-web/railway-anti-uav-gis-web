// 仅对新建的本机测试进程执行。实际点击演练控制台、方案切换和历史记录，保存验收截图。
const {chromium}=require("playwright");
const assert=require("node:assert/strict");
const path=require("node:path");
const {pathToFileURL}=require("node:url");

// 每次操作等待服务确认，防止把按钮高亮当成计算完成。
async function run(){
  const port=process.env.MONITOR_TEST_PORT;
  assert.ok(port && port!=="8000","必须使用独立测试端口");
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH ||
    (process.platform==="win32"?"C:/Program Files/Google/Chrome/Application/chrome.exe":undefined)});
  try{
    const page=await browser.newPage({viewport:{width:1680,height:1000}});
    page.setDefaultTimeout(16000);
    const errors=[];
    page.on("pageerror",e=>{errors.push(e.message);console.error(e.message);});
    let offline=false, calls=0;
    await page.route("**/*",route=>{
      const u=new URL(route.request().url());
      if(u.pathname.startsWith("/api/v1/monitor"))calls++;
      if(u.protocol.startsWith("http") && (offline||u.hostname!=="127.0.0.1"))return route.abort();
      return route.continue();
    });
    const frame=()=>page.evaluate(()=>window.__RAILWAY_WORLD__.getViewFrame());
    const capture=async name=>{
      if(process.env.MONITOR_SCREEN)await page.screenshot({path:process.env.MONITOR_SCREEN.replace(/\.png$/i,"_"+name+".png")});
    };
    const click=async selector=>{
      const [reply]=await Promise.all([page.waitForResponse(r=>r.request().method()==="POST"&&r.url().includes("/monitor/")),
        page.locator(selector).click()]);
      assert.equal(reply.status(),200,selector+" 请求失败");
      const f=await reply.json();
      console.log(selector,f.worldSec,f.targets.find(t=>t.id==="B")?.response.status);
      await page.waitForFunction(({revision,sessionId})=>{
        const t=window.__RAILWAY_WORLD__.getViewFrame();
        return t.revision===revision && t.sessionId===sessionId;
      },{revision:f.revision,sessionId:f.sessionId});
      return f;
    };
    await page.goto("http://127.0.0.1:"+port+"/monitor",{waitUntil:"domcontentloaded"});
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__?.getViewFrame()?.source==="python");
    await click("#btnPlayPause");
    const start=(await frame()).worldSec;
    await page.locator('[data-select-target="B"]').click();
    await page.locator("#btnToggleDrawer").click();
    assert.equal(await page.locator("#hudPlanCount").innerText(),"5 项");
    assert.ok(await page.locator("#selectSpawnIntent").isVisible());
    assert.equal(await page.locator("#forecastDetail").evaluate(el=>el.open),false);
    assert.ok((await page.locator("#detailMetaLine").innerText()).includes("老张（#P-02）"));
    assert.ok(await page.locator('input[name="baseTileMode"][value="online"]').isChecked());
    await capture("输入抽屉");
    // 复现反馈截图风场，暂停下核对 B 机的两条试算和未回应分支。
    for (const [field,value] of [["inputWindSpeed","11.9"],["inputWindBearing","169"]]) {
      const response=page.waitForResponse(r=>r.url().endsWith("/monitor/control"));
      await page.locator("#"+field).evaluate((input,v)=>{
        input.value=v;
        input.dispatchEvent(new Event("input",{bubbles:true}));
        input.dispatchEvent(new Event("change",{bubbles:true}));
      },value);
      const result=await (await response).json();
      await page.waitForFunction(rev=>window.__RAILWAY_WORLD__.getViewFrame().revision===rev,result.revision);
    }
    await page.locator("#btnToggleDrawer").click();
    await page.locator('[data-route="divert"]').click();
    assert.ok((await page.locator("#pilotMode").innerText()).includes("手动"));
    const input=await frame();
    assert.equal(input.wind.speed,11.9);
    assert.equal(input.wind.bearing,169);
    assert.equal(input.selectedTargetId,"B");
    await capture("B机手动方案");
    await click('[data-pilot-event="notice"]');
    const waiting=await click('[data-pilot-event="no_reply"]');
    assert.equal(waiting.targets.find(t=>t.id==="B").response.due,null);
    await capture("B机未回应");
    await page.locator("#btnToggleDrawer").click();
    const busy=await click('[data-scenario="busy"]');
    assert.equal(busy.targets.length,6);
    await click('[data-scenario="clean"]');
    assert.equal((await frame()).targets.length,0);
    await page.selectOption("#selectSpawnIntent","field_work");
    await page.locator("#btnArmMapSpawn").click();
    await page.locator(".leaflet-container").first().click({position:{x:560,y:220}});
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__.getViewFrame().targets.length===1);
    const inserted=await frame();
    assert.equal(inserted.selectedTargetId,"E");
    assert.equal(inserted.targets[0].intent,"field_work");
    await page.locator("#comparisonDetail summary").click();
    assert.ok((await page.locator("#cmPreviewList").innerText()).includes("仅记录通报"));
    await page.locator("#comparisonDetail summary").click();
    await capture("地块投放");
    await click("#btnPlayPause");
    await page.locator("#btnToggleDrawer").click();
    await click('[data-pilot-event="verify"]');
    await capture("人工核验");
    await click('[data-pilot-event="unreachable"]');
    assert.ok(await page.locator('[data-pilot-event="notice"]').isHidden());
    await click('[data-pilot-event="verify"]');
    await click('[data-pilot-event="contact"]');
    assert.equal((await frame()).targets[0].registered,false);
    assert.ok((await page.locator("#detailMetaLine").innerText()).includes("未报备"));
    await click('[data-pilot-event="notice"]');
    await click('[data-pilot-event="no_reply"]');
    assert.equal((await frame()).targets[0].response.status,"未回应");
    await capture("未回应");
    await page.locator("#btnToggleDrawer").click();
    await click("#chkAutoPilotResp");
    assert.equal((await frame()).pilotDelay,15);
    await page.selectOption("#pilotDelay","6");
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__.getViewFrame().pilotDelay===6);
    await click('[data-scenario="gust"]');
    await page.locator('[data-select-target="B"]').click();
    await click("#btnToggleSignal");
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__.getViewFrame().targets.some(t=>t.id==="B"&&t.signalLost));
    await click("#btnToggleSignal");
    const changed=await click('[data-wind-preset="7.2,206"]');
    assert.equal(changed.wind.speed,7.2);
    await click("#btnDelayTrain");
    await click("#btnDispatchTrain");
    await click('[data-scenario="gust"]');
    await page.locator("#btnToggleDrawer").click();
    await page.locator('[data-select-target="B"]').click();
    await click('[data-speed="2"]');
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__.getViewFrame().worldSec>=22);
    const frozen=await click("#btnPlayPause");
    assert.ok(frozen.paused);
    await page.waitForTimeout(1100);
    assert.equal((await frame()).worldSec,frozen.worldSec);
    // 改变单个输入，暂停下比较同秒两种响应曲线。
    await page.locator("#btnToggleDrawer").click();
    await click('[data-wind-preset="7.2,206"]');
    assert.equal((await frame()).pilotDelay,6);
    assert.ok((await frame()).autoPilotResponse);
    await page.locator("#btnToggleDrawer").click();
    await capture("新监测");
    await page.locator("#comparisonDetail summary").click();
    await page.locator('[data-compare="turn"]').click();
    assert.equal((await frame()).targets.find(t=>t.id==="B").prediction.cooperative.action,"turn");
    await page.locator('[data-compare="divert"]').click();
    await page.locator("#comparisonDetail summary").click();
    await page.locator(".monitor-sidebar").evaluate(e=>e.scrollTop=0);
    await click('[data-pilot-event="rail"]');
    await click('[data-pilot-event="notice"]');
    await click('[data-speed="1"]');
    await click("#btnPlayPause");
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__.getViewFrame().targets.find(t=>t.id==="B")?.response.route==="divert");
    await capture("模拟转离");
    await page.locator(".events-card summary").click();
    await page.locator("#monitorEventList [data-seek-sec]").first().click();
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__.getViewFrame().reviewMode);
    assert.ok(await page.locator("#pilotActions").isHidden());
    await page.locator("#btnReturnLive").click();
    assert.equal((await frame()).reviewMode,false);
    console.log("Python controls, comparison, scenario, signal, rail, auto pilot, history OK", start,frozen.worldSec);
    offline=true;
    await page.addInitScript(()=>Object.defineProperty(navigator,"onLine",{value:false}));
    await page.goto(pathToFileURL(path.resolve(__dirname,"../index.html")).href,{waitUntil:"domcontentloaded"});
    const count=calls;
    await page.waitForFunction(()=>window.__RAILWAY_WORLD__?.getViewFrame()?.worldSec>0);
    await page.locator('[data-select-target="B"]').click();
    assert.ok(await page.locator("#pilotActions").isHidden());
    assert.equal(await page.locator(".nav-tab[data-page=sandbox]").isDisabled(),false);
    await capture("原JS版");
    await page.locator(".nav-tab[data-page=sandbox]").click();
    assert.ok(await page.locator("#pageSandbox").isVisible());
    await page.locator(".nav-tab[data-page=plans]").click();
    assert.ok(await page.locator("#pagePlans").isVisible());
    assert.equal(calls,count);
    assert.deepEqual(errors,[]);
    console.log("file:// old JS, sandbox, plans independent OK");
  }finally{await browser.close();}
}

run().catch(e=>{console.error(e);process.exitCode=1;});
