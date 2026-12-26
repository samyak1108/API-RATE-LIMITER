// Load test for the rate limiter. Run with k6 (https://k6.io).
//   k6 run loadtest/k6.js
//   k6 run -e BASE_URL=https://YOUR-APP.onrender.com -e VUS=20 -e SECONDS=30 loadtest/k6.js
// Add -e ALGORITHM=sliding_window if the app runs with ALGORITHM=sliding_window.
//
// Every virtual user sends requests as fast as it can from ONE client IP, so
// almost everything is blocked. That is the point: it measures how fast the
// limiter decides, and checks it never allows more than the bucket permits.
import http from "k6/http";
import { Counter } from "k6/metrics";

const BASE = __ENV.BASE_URL || "http://127.0.0.1:8000";
const VUS = Number(__ENV.VUS || 20);
const SECONDS = Number(__ENV.SECONDS || 30);
const ALGORITHM = __ENV.ALGORITHM || "token_bucket";

// Must match the anonymous plan in app/config.py
const CAPACITY = 5;
const RATE = 5 / 60; // tokens per second

const allowed = new Counter("allowed_200");
const blocked = new Counter("blocked_429");
const unexpected = new Counter("unexpected_status");

export const options = {
  vus: VUS,
  duration: `${SECONDS}s`,
  summaryTrendStats: ["avg", "med", "p(90)", "p(95)", "p(99)", "max"],
  thresholds: {
    unexpected_status: ["count==0"],
    "http_req_duration{name:limited}": ["p(95)<1000"],
    "http_req_duration{name:health}": ["max>=0"], // makes k6 report this one too
  },
};

export default function () {
  // The limited route: one decision = one Redis call
  const res = http.get(`${BASE}/`, {
    headers: { Accept: "application/json" },
    tags: { name: "limited" },
  });
  const ours = Object.keys(res.headers).some(
    (k) => k.toLowerCase() === "x-ratelimit-limit"
  );
  if (res.status === 200 && ours) allowed.add(1);
  else if (res.status === 429 && ours) blocked.add(1);
  else unexpected.add(1); // e.g. an error, or a 429 from something else

  // Not limited, no Redis: shows the cost of the network alone
  http.get(`${BASE}/health`, { tags: { name: "health" } });
}

export function handleSummary(data) {
  const secs = data.state.testRunDurationMs / 1000;
  const v = (name, key) =>
    data.metrics[name] && data.metrics[name].values[key] !== undefined
      ? data.metrics[name].values[key]
      : 0;
  const ms = (x) => x.toFixed(1) + " ms";

  const a = v("allowed_200", "count");
  const b = v("blocked_429", "count");
  const odd = v("unexpected_status", "count");
  const windowSecs = CAPACITY / RATE;
  const bound =
    ALGORITHM === "sliding_window"
      ? CAPACITY * (Math.floor(secs / windowSecs) + 1)
      : Math.ceil(CAPACITY + RATE * secs) + 1;

  const lim = "http_req_duration{name:limited}";
  const hl = "http_req_duration{name:health}";

  const lines = [
    "",
    "==== Rate limiter load test ====",
    `Target:            ${BASE}`,
    `Algorithm:         ${ALGORITHM}`,
    `Virtual users:     ${VUS}, for ${secs.toFixed(0)} seconds`,
    "",
    `Limiter decisions: ${a + b} (${((a + b) / secs).toFixed(0)} per second)`,
    `  allowed (200):   ${a}`,
    `  blocked (429):   ${b}`,
    `  unexpected:      ${odd}`,
    "",
    "Latency of a limited request (includes the Redis call)",
    `  median ${ms(v(lim, "med"))}   p95 ${ms(v(lim, "p(95)"))}   p99 ${ms(v(lim, "p(99)"))}   max ${ms(v(lim, "max"))}`,
    "Latency of /health (no limiter, no Redis)",
    `  median ${ms(v(hl, "med"))}   p95 ${ms(v(hl, "p(95)"))}   p99 ${ms(v(hl, "p(99)"))}   max ${ms(v(hl, "max"))}`,
    `Median difference vs /health: ${ms(v(lim, "med") - v(hl, "med"))} (small or negative values are noise)`,
    "",
    `Correctness: at most ${bound} requests may be allowed in ${secs.toFixed(0)}s ` +
      (ALGORITHM === "sliding_window"
        ? `(${CAPACITY} per rolling ${windowSecs}s). Allowed: ${a}.`
        : `(${CAPACITY} burst + ${RATE.toFixed(3)}/s refill + 1). Allowed: ${a}.`),
    a <= bound ? "RESULT: PASS, the limit held under load." : "RESULT: FAIL, too many requests got through!",
    "",
  ];
  return { stdout: lines.join("\n") };
}
