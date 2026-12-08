import { expect } from 'chai';
import request from 'supertest';

import { createApp } from '../src/app.js';
import { createMetrics } from '../src/metrics.js';
import { startFakeAi } from './fake-ai.js';

describe('gateway production basics', () => {
  let ai;
  afterEach(async () => { await ai?.close(); ai = null; });

  it('exposes request counts, latency and rate-limit hits at /metrics', async () => {
    ai = await startFakeAi();
    const app = createApp({ aiServiceUrl: ai.url, metrics: createMetrics(), rateLimitPerMinute: 2 });
    await request(app).post('/api/chat').send({ message: 'a' });
    await request(app).post('/api/chat').send({ message: 'b' });
    await request(app).post('/api/chat').send({ message: 'c' }); // limited
    await request(app).post('/api/chat').send({});              // limited before validation
    await request(app).get('/health');
    const m = (await request(app).get('/metrics')).body;
    expect(m.requests).to.deep.equal({ 'POST /api/chat 200': 2, 'POST /api/chat 429': 2 });
    expect(m.rate_limited).to.equal(2);
    expect(m.latency_ms.count).to.equal(4);
    expect(m.latency_ms.p95).to.be.at.least(m.latency_ms.p50);
  });

  it('has no /metrics route unless metrics are enabled', async () => {
    const app = createApp({ aiServiceUrl: 'http://127.0.0.1:1' });
    expect((await request(app).get('/metrics')).status).to.equal(404);
  });

  it('keeps a bounded latency window and handles an empty snapshot', () => {
    const m = createMetrics(3);
    expect(m.snapshot().latency_ms).to.deep.equal({ count: 0, avg: 0, p50: 0, p95: 0, max: 0 });
    [5, 1, 9, 7].forEach((ms) => m.recordRequest('/api/chat', 200, ms));
    expect(m.snapshot().latency_ms).to.include({ count: 3, max: 9 });
    m.recordRequest('/health', 200, 1);
    expect(m.snapshot().requests).to.deep.equal({ '/api/chat 200': 4 });
  });

  it('writes one structured log line per request with request and session ids', async () => {
    ai = await startFakeAi();
    const lines = [];
    const logger = { info: (o) => lines.push(o), warn: (o) => lines.push(o), error: (o) => lines.push(o) };
    const app = createApp({ aiServiceUrl: ai.url, logger });
    await request(app).post('/api/chat').set('X-Request-Id', 'rid-42')
      .send({ message: 'hi', session_id: '6f0c2c1e-3b4f-4b8e-9d55-0f6a8a3c9e21' });
    const line = lines.find((l) => l.msg === 'request');
    expect(line).to.include({ request_id: 'rid-42', method: 'POST', path: '/api/chat', status: 200,
      session_id: '6f0c2c1e-3b4f-4b8e-9d55-0f6a8a3c9e21' });
    expect(line.duration_ms).to.be.a('number');
  });

  it('logs upstream failures with the request id', async () => {
    const lines = [];
    const logger = { info: () => {}, warn: (o) => lines.push(o), error: (o) => lines.push(o) };
    const app = createApp({ aiServiceUrl: 'http://127.0.0.1:1', logger });
    await request(app).post('/api/chat').set('X-Request-Id', 'rid-7').send({ message: 'hi' });
    expect(lines[0]).to.include({ msg: 'upstream_error', request_id: 'rid-7' });
  });
});
