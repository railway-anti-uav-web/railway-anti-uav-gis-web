"""验证监测页一至三级设备柔性驱离、定向波束停波、自动逐级升级、单机切回手动及暂停同秒多步回看。"""

import unittest

from backend.api.monitor_routes import build_monitor


def pick(frame: dict, name: str = "B") -> dict:
    """按目标代号提取帧中的目标对象。"""
    return next(t for t in frame["targets"] if t["id"] == name)


class MonitorCountermeasures(unittest.TestCase):
    """采用可控模拟时钟，逐项核查设备反制闭环与同秒回看隔离。"""

    def setUp(self):
        """建立从 0 秒起算的独立监测实例。"""
        self.sec = 0
        self.mon = build_monitor(timer=lambda: self.sec)
        self.frame = self.mon.snapshot()

    def advance(self, seconds: int) -> dict:
        """推进模拟时钟指定秒数并读取最新帧。"""
        self.sec += seconds
        self.frame = self.mon.snapshot()
        return self.frame

    def version(self) -> dict:
        """构造当前请求所需的会话版本三元组。"""
        return {k: self.frame[k] for k in ("sessionId", "revision", "sourceSec")}

    def respond(self, action: str, name: str = "B", **extra) -> dict:
        """向指定目标提交一次响应或设备驱离事件。"""
        t = pick(self.frame, name)
        self.frame = self.mon.respond(**self.version(), id=name, flightId=t["flightId"], action=action, **extra)
        return self.frame

    def control(self, action: str, **params) -> dict:
        """提交一次全局控制台操作。"""
        self.frame = self.mon.control(**self.version(), action=action, **params)
        return self.frame

    def test_preview_and_gps_beam_shutdown(self):
        """高风险目标输出一至三级预演表；下发 GPS 欺骗后亮起波束，触地瞬间功率归零并撤除波束。"""
        self.advance(25)
        b = pick(self.frame, "B")
        cms = b["countermeasures"]
        self.assertTrue(len(cms) >= 5)
        self.assertTrue(any(m["recommended"] for m in cms))
        gps = next(m for m in cms if m["key"] == "gps_spoof")
        self.assertTrue(gps["available"])
        # 下发二级 GPS 欺骗诱导降落：当秒波束激活，保存了执行前原预测
        self.respond("countermeasure", "B", method="gps_spoof")
        b_cmd = pick(self.frame, "B")
        self.assertIsNotNone(b_cmd["activeBeam"])
        self.assertGreater(b_cmd["activeBeam"]["powerPct"], 0)
        self.assertIsNotNone(b_cmd.get("previousPrediction"))
        # 2.5s 锁定 + 3.2s 缓降 = 第 6 秒内平稳触地停桨，功率立刻归零、activeBeam 消失，风险降为常态
        self.advance(6)
        b_land = pick(self.frame, "B")
        self.assertEqual(b_land["lastObservation"]["mode"], "controlled_landed")
        self.assertIsNone(b_land["activeBeam"])
        self.assertEqual(b_land["disposition"]["powerPct"], 0)
        self.assertEqual(b_land["risk"]["rank"], 1)
        self.assertIn("resume", b_land["response"]["actions"])

    def test_unregistered_device_and_range_constraint(self):
        """未报备黑飞目标禁用短信劝离，但无需人工联系即可直接执行声学或电磁驱离；超距手段被拦截。"""
        self.advance(25)
        c = pick(self.frame, "C")
        by_key = {m["key"]: m for m in c["countermeasures"]}
        self.assertFalse(by_key["sms_voice"]["available"])
        # B 机距桥西低空雷达站超过 220m 捕捉网射程上限，应被标记不可用并拒绝强行下发
        b_by_key = {m["key"]: m for m in pick(self.frame, "B")["countermeasures"]}
        self.assertFalse(b_by_key["capture_net"]["available"])
        with self.assertRaises(ValueError):
            self.respond("countermeasure", "B", method="capture_net")
        # 定向电磁干扰射程 3000m，可直接对未报备 C 机下发并产生波束
        self.respond("countermeasure", "C", method="em_directional")
        c_after = pick(self.frame, "C")
        self.assertEqual(c_after["disposition"]["activeMethodKey"], "em_directional")
        self.assertIsNotNone(c_after["activeBeam"])

    def test_auto_escalation_and_manual_takeover(self):
        """开启自动升级后，强风下飞手劝离逆风退避受阻时自动升级为二级 GPS 受控降落；单机切回手动可阻断自动动作。"""
        self.advance(24)
        self.control("wind", speed=10.5, bearing=206)
        self.control("escalate", enabled=True)
        self.assertTrue(self.frame["autoEscalate"])
        # 先验证单机切回手动接管：开启自动回执与自动升级后点 manual，倒计时立即清除且不再自动越级
        self.control("pilot", enabled=True, pilotDelay=6)
        self.respond("notice", "B", route="turn")
        self.assertIsNotNone(pick(self.frame, "B")["response"]["due"])
        self.assertIn("manual", pick(self.frame, "B")["response"]["actions"])
        self.respond("manual", "B")
        self.assertIsNone(pick(self.frame, "B")["response"]["due"])
        self.assertTrue(pick(self.frame, "B")["response"]["manualLocked"])
        self.advance(12)
        self.assertIsNone(pick(self.frame, "B")["disposition"].get("activeMethodKey"))

        # 重新对 B 发提醒解锁手动锁定，让飞手执行逆风返航：因 10.5 m/s 大风飞不动，5 秒后自动升级为 GPS 欺骗降落
        self.control("pilot", enabled=False)
        self.respond("ack", "B")
        self.respond("turn", "B")
        # 手动解锁以允许自动升级接管该架次
        self.mon._manual_locks.clear()
        self.advance(6)
        b_esc = pick(self.frame, "B")
        self.assertEqual(b_esc["disposition"].get("activeMethodKey"), "gps_spoof")
        self.assertTrue(any(e["action"] == "escalate" for e in self.frame["events"]))

    def test_paused_same_second_multi_step_review(self):
        """暂停在同一秒连续点击提醒、回执、执行三步，按各自事件 revision 回看可分别还原每一步的独立状态。"""
        self.advance(24)
        self.control("pause", enabled=True)
        f_notice = self.respond("notice", "B", route="divert")
        rev_notice = f_notice["revision"]
        f_ack = self.respond("ack", "B")
        rev_ack = f_ack["revision"]
        f_divert = self.respond("divert", "B")
        rev_divert = f_divert["revision"]

        # 同一演练秒 (24s) 的三个修订号分别回看，核对每一步状态互不覆盖
        s1 = self.mon.review(self.frame["sessionId"], 24, revision=rev_notice)
        s2 = self.mon.review(self.frame["sessionId"], 24, revision=rev_ack)
        s3 = self.mon.review(self.frame["sessionId"], 24, revision=rev_divert)
        self.assertEqual(s1["worldSec"], 24)
        self.assertIsNone(pick(s1, "B")["disposition"]["ackSec"])
        self.assertIsNotNone(pick(s2, "B")["disposition"]["ackSec"])
        self.assertIsNone(pick(s2, "B")["disposition"]["turnStartSec"])
        self.assertIsNotNone(pick(s3, "B")["disposition"]["turnStartSec"])
        self.assertIsNotNone(pick(s3, "B").get("previousPrediction"))

    def test_live_running_clock_wind_and_countermeasure(self):
        """实时运行时钟在轮询间隔内自然跳秒时，拖动实时风速滑块或下发驱离不应误报 409，但被其他指令抢改后仍须拦截。"""
        snap = self.mon.snapshot()
        # 模拟浏览器拿到第 0 秒快照后，真实时钟推进了 2 秒（未发其他指令），此时拖动风速滑块应直接生效
        self.sec = 2
        updated = self.mon.control(
            sessionId=snap["sessionId"],
            revision=snap["revision"],
            sourceSec=int(snap["sourceSec"]),
            action="wind",
            speed=11.4,
            bearing=195,
        )
        self.assertEqual(updated["worldSec"], 2)
        self.assertEqual(updated["wind"]["speed"], 11.4)
        self.assertEqual(updated["wind"]["bearing"], 195)
        # 若另一窗口已先一步修改了风速（revision 额外递增），再拿旧快照提交则必须拒绝
        with self.assertRaises(ValueError):
            self.mon.control(
                sessionId=snap["sessionId"],
                revision=snap["revision"],
                sourceSec=int(snap["sourceSec"]),
                action="wind",
                speed=5.0,
                bearing=180,
            )


class MonitorCountermeasureHTTP(unittest.IsolatedAsyncioTestCase):
    """通过 FastAPI HTTP 路由端到端校验设备驱离、自动升级开关、单机手动接管与按 revision 历史回看。"""

    async def test_http_countermeasure_and_step_history(self):
        """检查 /response 的 countermeasure/manual、/control 的 escalate 及 /history?revision=... 参数。"""
        from unittest.mock import patch
        import httpx
        from backend.main import app

        sec = 0
        mon = build_monitor(timer=lambda: sec)
        with patch("backend.api.monitor_routes.current_monitor", return_value=mon):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                await client.get("/api/v1/monitor/snapshot")
                sec = 24
                snap = (await client.get("/api/v1/monitor/snapshot")).json()
                base = {"sessionId": snap["sessionId"], "revision": snap["revision"],
                        "sourceSec": int(snap["sourceSec"])}
                # 1. 开启自动逐级升级开关
                esc_res = await client.post("/api/v1/monitor/control", json={**base, "action": "escalate", "enabled": True})
                self.assertEqual(esc_res.status_code, 200)
                snap = esc_res.json()
                self.assertTrue(snap["autoEscalate"])
                # 2. 暂停并在同一秒依次发送设备驱离与单机手动接管，检查同秒按 revision 回看
                p_res = await client.post("/api/v1/monitor/control", json={
                    "sessionId": snap["sessionId"], "revision": snap["revision"],
                    "sourceSec": int(snap["sourceSec"]), "action": "pause", "enabled": True,
                })
                snap = p_res.json()
                b = pick(snap, "B")
                self.assertTrue(all("secSamples" in m for m in b["countermeasures"] if m["available"]))
                cm_res = await client.post("/api/v1/monitor/response", json={
                    "sessionId": snap["sessionId"], "revision": snap["revision"],
                    "sourceSec": int(snap["sourceSec"]), "id": "B", "flightId": b["flightId"],
                    "action": "countermeasure", "method": "gps_spoof",
                })
                self.assertEqual(cm_res.status_code, 200)
                cm_frame = cm_res.json()
                rev_cm = cm_frame["revision"]
                self.assertIsNotNone(pick(cm_frame, "B")["activeBeam"])

                man_res = await client.post("/api/v1/monitor/response", json={
                    "sessionId": cm_frame["sessionId"], "revision": cm_frame["revision"],
                    "sourceSec": int(cm_frame["sourceSec"]), "id": "B", "flightId": b["flightId"],
                    "action": "manual",
                })
                self.assertEqual(man_res.status_code, 200)
                man_frame = man_res.json()
                self.assertTrue(pick(man_frame, "B")["response"]["manualLocked"])

                # 按 cm_frame 的 revision 回看时应尚未锁定手动接管
                hist = (await client.get(
                    f"/api/v1/monitor/history?session={snap['sessionId']}&second=24&revision={rev_cm}"
                )).json()
                self.assertTrue(hist["reviewMode"])
                self.assertFalse(pick(hist, "B")["response"]["manualLocked"])


if __name__ == "__main__":
    unittest.main()
