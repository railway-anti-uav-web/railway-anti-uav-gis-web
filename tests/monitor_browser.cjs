// 在本机 Chromium 验证 Python 同秒数据是否进入地图、队列和曲线，同时检查原文件入口。
const { chromium } = require("playwright");
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

// 读取一次完整渲染后的状态，防止两次取值之间恰好发生整秒刷新。
async function checkFrame(page, expectedId) {
  const state = await page.evaluate(() => {
    const f = window.__RAILWAY_WORLD__.getViewFrame();
    const t = f.targets.find(a => a.id === f.selectedTargetId);
    const chart = document.querySelector("#distanceTrendCanvas");
    return {
      sec: f.worldSec, id: t.id, source: f.source, observed: t.lastObservation.sec,
      queue: document.querySelector(".target-row.is-selected")?.dataset.selectTarget,
      map: document.querySelector(".uav-marker-root.is-selected .uav-puck")?.textContent,
      detail: document.querySelector("#detailTargetName").textContent,
      value: document.querySelector("#metricCurDist").textContent,
      expected: t.prediction.currentDist.toFixed(1) + " m",
      chartSameTarget: window.chartTarget === t,
      chartSeconds: window.chartTarget?.prediction.computedAtSec,
      chartDrawn: chart.getContext("2d").getImageData(0,0,chart.width,chart.height).data.some(v => v),
      clock: document.querySelector("#clockDisplay").textContent, expectedClock: f.clock,
      disabled: document.getElementById("btnSendToSandbox").disabled
    };
  });
  assert.equal(state.source, "python");
  assert.equal(state.id, expectedId);
  assert.equal(state.map, state.id);
  assert.equal(state.queue, state.id);
  assert.ok(state.detail.startsWith(state.id + " ·"));
  assert.equal(state.value, state.expected);
  assert.equal(state.clock, state.expectedClock);
  assert.equal(state.observed, state.sec);
  assert.equal(state.chartSeconds, state.sec);
  assert.ok(state.chartSameTarget && state.chartDrawn && state.disabled);
  return state.sec;
}

// 只访问回环地址。故障模拟只影响当前浏览器，不关闭服务或改变后端世界。
async function run() {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROME_PATH ||
    (process.platform === "win32" ? "C:/Program Files/Google/Chrome/Application/chrome.exe" : undefined)});
  try {
    const page = await browser.newPage({viewport:{width:1680,height:950}});
    page.setDefaultTimeout(14000);
    const errors = [];
    page.on("pageerror", error => {errors.push(error.message); console.error(error.message);});
    let mode = "live", requests = 0;
    await page.route("**/*", route => {
      const url = new URL(route.request().url());
      if (url.protocol.startsWith("http") && url.hostname !== "127.0.0.1") return route.abort();
      if (url.pathname === "/api/v1/monitor/snapshot") {
        requests++;
        if (mode === "offline") return route.abort();
      }
      return route.continue();
    });
    const url = "http://127.0.0.1:" + (process.env.MONITOR_PORT || "8000") + "/monitor";
    await page.goto(url,{waitUntil:"domcontentloaded"});
    await page.waitForFunction(() => document.querySelector("#liveStatusPill").textContent === "后端运行");
    // 记录原曲线函数真正收到的对象，保留原始 Canvas 绘制行为。
    await page.evaluate(() => {
      const render = window.CloseupGraphics.renderDistanceTrendChart;
      window.CloseupGraphics.renderDistanceTrendChart = (canvas,t) => {
        window.chartTarget = t;
        return render(canvas,t);
      };
    });
    for (const id of ["A","B"]) {
      await page.locator('[data-select-target="'+id+'"]').click();
      await checkFrame(page,id);
    }
    const initial = await checkFrame(page,"B");
    await page.waitForFunction(t => window.__RAILWAY_WORLD__.getViewFrame().worldSec > t, initial);
    await checkFrame(page,"B");
    // 在一场新启动的演练中进行写入检查。普通页面测试不向已有演练发送事件。
    if (process.env.MONITOR_PILOT === "1") {
      assert.ok(initial < 15, "写入检查需要新启动的演练");
      const command = async action => {
        const [reply] = await Promise.all([
          page.waitForResponse(r => r.url().endsWith("/api/v1/monitor/response")),
          page.locator('[data-pilot-event="'+action+'"]').click()
        ]);
        assert.equal(reply.status(), 200);
        const frame = await reply.json();
        await page.waitForFunction(v => window.__RAILWAY_WORLD__.getViewFrame().revision >= v,frame.revision);
        return frame.targets.find(t => t.id === frame.events[0].id);
      };
      const capture = async name => {
        if (process.env.MONITOR_SCREEN) await page.screenshot({path:process.env.MONITOR_SCREEN.replace(/\.png$/i,"_"+name+".png")});
      };
      await page.locator('[data-select-target="C"]').click();
      assert.equal(await page.locator('[data-pilot-event="notice"]').isVisible(),false);
      assert.ok((await command("report")).response.reportedSec != null);
      await page.locator('[data-select-target="B"]').click();
      await page.waitForFunction(() => window.__RAILWAY_WORLD__.getViewFrame().worldSec >= 24,null,{timeout:30000});
      assert.equal((await command("notice")).disposition.ackSec,null);
      const acknowledged = await command("ack");
      assert.ok(acknowledged.disposition.ackSec != null && acknowledged.disposition.turnStartSec == null);
      await capture("回执");
      const turning = await command("turn");
      assert.ok(turning.disposition.turnStartSec != null && turning.disposition.clearedSec == null);
      await page.waitForFunction(t => window.__RAILWAY_WORLD__.getViewFrame().worldSec >= t+1, turning.disposition.turnStartSec);
      await capture("返航");
      await page.waitForFunction(() => document.querySelector("#verifyStatusPill").textContent === "已解除",null,{timeout:18000});
      await checkFrame(page,"B");
      await capture("复核");
      console.log("C report and B notice, ack, turn, observed clearance OK");
    }
    if (process.env.MONITOR_SCREEN && process.env.MONITOR_PILOT !== "1") {
      await page.waitForFunction(() => window.__RAILWAY_WORLD__.getViewFrame().worldSec >= 25, null,{timeout:34000});
      await page.screenshot({path:process.env.MONITOR_SCREEN});
      // 新启动的样例在第 30 秒切风。只在从头观看时校验这个进程的第一次切风。
      if (initial < 20) {
        await page.waitForFunction(() => window.__RAILWAY_WORLD__.getViewFrame().worldSec >= 30);
        await checkFrame(page, "B");
        assert.ok((await page.locator("#topWindText").innerText()).includes("吹向 25°"));
        await page.screenshot({path:process.env.MONITOR_SCREEN.replace(/\.png$/i,"_切风后.png")});
        console.log("Wind change verified");
      }
    }
    mode = "offline";
    await page.waitForFunction(() => document.querySelector("#liveStatusPill").textContent === "数据停止更新");
    const last = await checkFrame(page,"B");
    await page.waitForTimeout(1500);
    assert.equal(await checkFrame(page,"B"),last);
    mode = "live";
    await page.waitForFunction(t => window.__RAILWAY_WORLD__.getViewFrame().worldSec > t, last);
    const resumed = await checkFrame(page,"B");
    console.log("Python seconds",initial,last,resumed,"map/queue/chart + freeze/resume OK");
    // 本地文件应保持独立时钟。模拟离线以避免向第三方申请底图。
    await page.addInitScript(() => Object.defineProperty(navigator,"onLine",{value:false}));
    await page.goto(pathToFileURL(path.resolve(__dirname,"../index.html")).href,{waitUntil:"domcontentloaded"});
    const count = requests;
    await page.waitForFunction(() => typeof window.__RAILWAY_WORLD__?.advanceTime === "function" &&
      window.__RAILWAY_WORLD__.getViewFrame().worldSec > 0);
    assert.equal(requests,count);
    assert.deepEqual(errors,[]);
    console.log("file:// independent JS clock OK");
  } finally {
    await browser.close();
  }
}

run().catch(error => { console.error(error); process.exitCode=1; });
