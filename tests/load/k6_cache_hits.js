// k6 Load Test: Tier-1 Exact (< 10 ms P95) & Tier-2 Semantic (< 35 ms P95) Cache Benchmarks
// Run:
//   k6 run -e BASE_URL=http://localhost:8000 -e API_KEY=lgw_live_xxx tests/load/k6_cache_hits.js

import http from "k6/http";
import { check } from "k6";
import { Trend } from "k6/metrics";

const exactHitDuration = new Trend("exact_cache_hit_ms", true);
const semanticHitDuration = new Trend("semantic_cache_hit_ms", true);

export const options = {
  scenarios: {
    exact_hits: {
      executor: "constant-vus",
      vus: 50,
      duration: "20s",
      exec: "runExactHit",
    },
    semantic_hits: {
      executor: "constant-vus",
      vus: 20,
      duration: "20s",
      startTime: "22s",
      exec: "runSemanticHit",
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.005"],
    exact_cache_hit_ms: ["p(95)<10"],
    semantic_cache_hit_ms: ["p(95)<35"],
  },
};

const BASE_URL = __ENV.BASE_URL || "http://localhost:8000";
const API_KEY = __ENV.API_KEY || "lgw_live_dev";
const HEADERS = {
  "Content-Type": "application/json",
  Authorization: `Bearer ${API_KEY}`,
};

export function setup() {
  // Warm cache with canonical FAQ prompt
  http.post(
    `${BASE_URL}/v1/chat/completions`,
    JSON.stringify({
      model: "gpt-4o-mini",
      temperature: 0.0,
      messages: [{ role: "user", content: "How do Redis Lua scripts guarantee atomicity?" }],
    }),
    { headers: HEADERS }
  );
}

export function runExactHit() {
  const res = http.post(
    `${BASE_URL}/v1/chat/completions`,
    JSON.stringify({
      model: "gpt-4o-mini",
      temperature: 0.0,
      messages: [{ role: "user", content: "How do Redis Lua scripts guarantee atomicity?" }],
    }),
    { headers: HEADERS }
  );
  check(res, {
    "200 OK": (r) => r.status === 200,
    "HIT_EXACT": (r) => r.headers["X-Gateway-Cache-Status"] === "HIT_EXACT",
  });
  exactHitDuration.add(res.timings.duration);
}

export function runSemanticHit() {
  const res = http.post(
    `${BASE_URL}/v1/chat/completions`,
    JSON.stringify({
      model: "gpt-4o-mini",
      temperature: 0.0,
      messages: [{ role: "user", content: "Explain why Redis Lua scripts execute atomically" }],
    }),
    { headers: HEADERS }
  );
  check(res, {
    "200 OK": (r) => r.status === 200,
    "cache hit": (r) =>
      r.headers["X-Gateway-Cache-Status"] === "HIT_SEMANTIC" ||
      r.headers["X-Gateway-Cache-Status"] === "HIT_EXACT",
  });
  semanticHitDuration.add(res.timings.duration);
}
