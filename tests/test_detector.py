"""探测仪入口只校验和暂存，不改监测世界。"""

import unittest

import httpx

from backend.adapters import detector
from backend.main import app

REPORT = {
    "deviceId": "radar-1",
    "observedAt": "2026-12-21T09:00:00+08:00",
    "vendorExtra": "ignored",
    "tracks": [{
        "trackId": "T-17",
        "lat": 31.2702,
        "lng": 115.2078,
        "altM": 28,
        "speedMps": 4.2,
        "headingDeg": 206,
        "confidence": 0.8,
    }],
}


class Detector(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        detector._latest = None
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()

    async def test_report_is_normalized_and_not_applied(self):
        response = await self.client.post("/api/v1/detector/reports", json=REPORT)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["appliedToMonitor"])
        obs = body["report"]["observations"][0]
        self.assertEqual(obs["coord"], [31.2702, 115.2078])
        self.assertEqual(obs["groundSpeed"], 4.2)
        status = (await self.client.get("/api/v1/detector/status")).json()
        self.assertEqual(status["source"], "simulation")
        self.assertFalse(status["detectorConnected"])
        self.assertEqual(status["trackCount"], 1)

    async def test_bad_coordinate_is_rejected(self):
        bad = {**REPORT, "tracks": [{"trackId": "T-17", "lat": 120, "lng": 115.2}]}
        response = await self.client.post("/api/v1/detector/reports", json=bad)
        self.assertEqual(response.status_code, 422)
