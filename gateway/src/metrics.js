// In-process metrics for the gateway, exposed at GET /metrics as JSON.
export function createMetrics(window = 1000) {
  const started = Date.now();
  const requests = new Map(); // "POST /api/chat 200" -> n
  const latency = [];
  let rateLimited = 0;

  const pct = (sorted, p) => (sorted.length
    ? sorted[Math.min(sorted.length - 1, Math.max(0, Math.round((p / 100) * (sorted.length - 1))))]
    : 0);
  const round = (n) => Math.round(n * 100) / 100;

  return {
    recordRequest(route, status, ms, method = '') {
      if (route === '/health' || route === '/metrics') return;
      const key = `${method ? `${method} ` : ''}${route} ${status}`;
      requests.set(key, (requests.get(key) ?? 0) + 1);
      latency.push(ms);
      if (latency.length > window) latency.shift();
    },
    recordRateLimited() { rateLimited += 1; },
    snapshot() {
      const sorted = [...latency].sort((a, b) => a - b);
      return {
        uptime_seconds: Math.round((Date.now() - started) / 100) / 10,
        requests: Object.fromEntries(requests),
        latency_ms: {
          count: sorted.length,
          avg: sorted.length ? round(sorted.reduce((a, b) => a + b, 0) / sorted.length) : 0,
          p50: round(pct(sorted, 50)),
          p95: round(pct(sorted, 95)),
          max: round(sorted.at(-1) ?? 0),
        },
        rate_limited: rateLimited,
      };
    },
  };
}
