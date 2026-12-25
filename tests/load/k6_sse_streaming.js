// k6 Load Test: 500+ Concurrent SSE Streams & Proxy Overhead Verification (SLO-1)
// Run:
//   k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_sse_streaming.js

import http from "k6/http";
import { check, sleep } from "k6";
import { Trend } from "k6/metrics";

const proxyOverheadMs = new Trend("gateway_proxy_overhead_ms", true);

export const options = {
  scenarios: {
    concurrent_sse: {
      executor: "ramping-vus",
      startVUs: 20,
      stages: [
        { duration: "15s", target: 200 },
        { duration: "30s", target: 500 },
        { duration: "30s", target: 500 },
        { duration: "10s", target: 0 },
      ],
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"], // < 1% dropped connections
    gateway_proxy_overhead_ms: ["p(95)<15"], // < 15 ms P95 gateway overhead
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const API_KEY = __ENV.API_KEY || "lgw_live_dev";

export default function () {
  const payload = JSON.stringify({
    model: __ENV.MODEL || "local/llama3.2",
    stream: true,
    temperature: 0.7, // Bypass cache to measure live proxy SSE overhead
    messages: [{ role: "user", content: `Load test ping VU=${__VU} iter=${__ITER}` }],
  });

  const res = http.post(`${BASE_URL}/v1/chat/completions`, payload, {
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${API_KEY}`,
    },
    timeout: "30s",
  });

  check(res, {
    "status is 200": (r) => r.status === 200,
    "contains SSE DONE": (r) => r.body && r.body.includes("data: [DONE]"),
    "has request id": (r) => Boolean(r.headers["X-Gateway-Request-Id"]),
  });

  // Approximate gateway overhead when pointed at 0ms mock_upstream_server.py
  const mockUpstreamMs = Number(__ENV.MOCK_UPSTREAM_MS || "0");
  const overhead = Math.max(0, res.timings.waiting - mockUpstreamMs);
  proxyOverheadMs.add(overhead);

  sleep(0.1);
}
