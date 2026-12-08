import { expect } from 'chai';
import request from 'supertest';

import { createApp, loadConfig } from '../src/app.js';
import { errorBody } from '../src/errors.js';
import { validateChatRequest } from '../src/validation.js';
import { json, parseSse, RESPONSE, SID, startFakeAi } from './fake-ai.js';

const sseParser = (res, cb) => {
  let text = '';
  res.setEncoding('utf8');
  res.on('data', (c) => { text += c; });
  res.on('end', () => cb(null, text));
};

describe('gateway', () => {
  let ai;
  let app;
  afterEach(async () => { await ai?.close(); ai = null; });

  async function setup(behaviour, opts = {}) {
    ai = await startFakeAi(behaviour);
    app = createApp({ aiServiceUrl: ai.url, rateLimitPerMinute: 100, ...opts });
  }

  describe('routing', () => {
    it('forwards POST /api/chat to /v1/chat and returns the contract', async () => {
      await setup();
      const res = await request(app).post('/api/chat').send({ message: 'ORD-1001 is cracked' });
      expect(res.status).to.equal(200);
      expect(res.body).to.deep.equal(RESPONSE);
      expect(ai.calls[0]).to.include({ method: 'POST', url: '/v1/chat' });
      expect(ai.calls[0].body).to.deep.equal({ message: 'ORD-1001 is cracked' });
    });

    it('forwards GET /api/sessions/:id', async () => {
      await setup();
      const res = await request(app).get(`/api/sessions/${SID.toUpperCase()}`);
      expect(res.status).to.equal(200);
      expect(ai.calls[0].url).to.equal(`/v1/sessions/${SID}`);
    });

    it('returns the error envelope for unknown routes', async () => {
      await setup();
      const res = await request(app).get('/api/nope');
      expect(res.status).to.equal(404);
      expect(res.body.error).to.include({ code: 'NOT_FOUND', retryable: false });
    });

    it('does not expose internal ai-service routes', async () => {
      await setup();
      const res = await request(app).post('/v1/chat').send({ message: 'hi' });
      expect(res.status).to.equal(404);
      expect(ai.calls).to.have.length(0);
    });
  });

  describe('validation', () => {
    const bad = [
      [{}, 'message: must be a string'],
      [{ message: '' }, 'must not be blank'],
      [{ message: '   ' }, 'must not be blank'],
      [{ message: 'x'.repeat(2001) }, 'at most 2000'],
      [{ message: 7 }, 'must be a string'],
      [{ message: 'hi', session_id: 'abc' }, 'session_id: must be a UUID'],
      [{ message: 'hi', admin: true }, 'unexpected field(s): admin'],
    ];
    bad.forEach(([body, expected]) => {
      it(`rejects ${JSON.stringify(body).slice(0, 40)} before reaching the ai-service`, async () => {
        await setup();
        const res = await request(app).post('/api/chat').send(body);
        expect(res.status).to.equal(400);
        expect(res.body.error.code).to.equal('VALIDATION_ERROR');
        expect(res.body.error.message).to.contain(expected);
        expect(ai.calls).to.have.length(0);
      });
    });

    it('rejects invalid JSON', async () => {
      await setup();
      const res = await request(app).post('/api/chat').set('content-type', 'application/json').send('{oops');
      expect(res.status).to.equal(400);
      expect(res.body.error.message).to.equal('body: invalid JSON');
    });

    it('rejects oversized bodies', async () => {
      await setup();
      const res = await request(app).post('/api/chat').send({ message: 'x'.repeat(20000) });
      expect(res.status).to.equal(400);
      expect(res.body.error.message).to.equal('body: too large');
    });

    it('rejects a non-UUID session id on the session route', async () => {
      await setup();
      const res = await request(app).get('/api/sessions/123');
      expect(res.status).to.equal(400);
    });

    it('trims the message and lower-cases the session id', () => {
      expect(validateChatRequest({ message: '  hi ', session_id: SID.toUpperCase() }).value)
        .to.deep.equal({ message: 'hi', session_id: SID });
      expect(validateChatRequest(null).error).to.contain('JSON object');
      expect(validateChatRequest([]).error).to.contain('JSON object');
      expect(validateChatRequest({ message: 'hi', session_id: null }).value).to.deep.equal({ message: 'hi' });
    });
  });

  describe('session pass-through', () => {
    it('passes session_id to the ai-service and returns it', async () => {
      await setup();
      const res = await request(app).post('/api/chat').send({ message: 'ORD-1001', session_id: SID });
      expect(ai.calls[0].body.session_id).to.equal(SID);
      expect(res.body.session_id).to.equal(SID);
    });

    it('relays SESSION_NOT_FOUND unchanged', async () => {
      const notFound = { error: { code: 'SESSION_NOT_FOUND', message: 'expired', retryable: false, request_id: 'r' } };
      await setup({ 'POST /v1/chat': (req, res) => json(res, 404, notFound) });
      const res = await request(app).post('/api/chat').send({ message: 'hi', session_id: SID });
      expect(res.status).to.equal(404);
      expect(res.body).to.deep.equal(notFound);
    });
  });

  describe('request ids', () => {
    it('creates a request id and forwards it', async () => {
      await setup();
      const res = await request(app).post('/api/chat').send({ message: 'hi' });
      expect(res.headers['x-request-id']).to.match(/^[0-9a-f-]{36}$/);
      expect(ai.calls[0].headers['x-request-id']).to.equal(res.headers['x-request-id']);
    });

    it('keeps the caller request id', async () => {
      await setup();
      const res = await request(app).post('/api/chat').set('X-Request-Id', 'abc-123').send({ message: 'hi' });
      expect(res.headers['x-request-id']).to.equal('abc-123');
      expect(ai.calls[0].headers['x-request-id']).to.equal('abc-123');
    });
  });

  describe('rate limiting', () => {
    it('returns RATE_LIMITED with Retry-After once the limit is hit', async () => {
      await setup({}, { rateLimitPerMinute: 2, rateLimitWindowMs: 60000 });
      await request(app).post('/api/chat').send({ message: 'a' });
      await request(app).post('/api/chat').send({ message: 'b' });
      const res = await request(app).post('/api/chat').send({ message: 'c' });
      expect(res.status).to.equal(429);
      expect(res.headers['retry-after']).to.equal('60');
      expect(res.body.error).to.include({ code: 'RATE_LIMITED', retryable: true });
      expect(ai.calls).to.have.length(2);
    });

    it('applies the same limit to the stream route', async () => {
      await setup({}, { rateLimitPerMinute: 1 });
      await request(app).post('/api/chat/stream').send({ message: 'a' }).buffer(true).parse(sseParser);
      const res = await request(app).post('/api/chat/stream').send({ message: 'b' });
      expect(res.status).to.equal(429);
    });

    it('does not rate-limit /health', async () => {
      await setup({}, { rateLimitPerMinute: 1 });
      for (let i = 0; i < 3; i += 1) {
        // eslint-disable-next-line no-await-in-loop
        expect((await request(app).get('/health')).status).to.equal(200);
      }
    });
  });

  describe('SSE proxy', () => {
    it('streams events from the ai-service unchanged', async () => {
      await setup();
      const res = await request(app).post('/api/chat/stream').send({ message: 'ORD-1001' })
        .buffer(true).parse(sseParser);
      expect(res.status).to.equal(200);
      expect(res.headers['content-type']).to.contain('text/event-stream');
      expect(res.headers['x-accel-buffering']).to.equal('no');
      const events = parseSse(res.body);
      expect(events.map((e) => e.event)).to.deep.equal(['session', 'status', 'final']);
      expect(events[1].data.message).to.equal('Looking up your order…');
      expect(events[2].data).to.deep.equal(RESPONSE);
      expect(ai.calls[0].headers.accept).to.equal('text/event-stream');
    });

    it('relays a JSON error from before the stream opened', async () => {
      const busy = { error: { code: 'SESSION_BUSY', message: 'busy', retryable: true, request_id: null } };
      await setup({ 'POST /v1/chat/stream': (req, res) => json(res, 409, busy) });
      const res = await request(app).post('/api/chat/stream').send({ message: 'hi', session_id: SID });
      expect(res.status).to.equal(409);
      expect(res.body).to.deep.equal(busy);
    });

    it('ends the stream with an error event if the ai-service drops mid-stream', async () => {
      await setup({
        'POST /v1/chat/stream': (req, res) => {
          res.writeHead(200, { 'content-type': 'text/event-stream' });
          res.write(`event: session\ndata: {"session_id":"${SID}"}\n\n`);
          setTimeout(() => res.socket.destroy(), 20);
        },
      });
      const res = await request(app).post('/api/chat/stream').send({ message: 'hi' }).buffer(true).parse(sseParser);
      const events = parseSse(res.body);
      expect(events[0].event).to.equal('session');
      expect(events.at(-1)).to.deep.include({ event: 'error' });
      expect(events.at(-1).data).to.include({ code: 'UPSTREAM_UNAVAILABLE', retryable: true });
    });

    it('times out a stalled stream with UPSTREAM_TIMEOUT', async () => {
      await setup({
        'POST /v1/chat/stream': (req, res) => {
          res.writeHead(200, { 'content-type': 'text/event-stream' });
          res.write(`event: session\ndata: {"session_id":"${SID}"}\n\n`);
        },
      }, { upstreamTimeoutMs: 100 });
      const res = await request(app).post('/api/chat/stream').send({ message: 'hi' }).buffer(true).parse(sseParser);
      expect(parseSse(res.body).at(-1).data.code).to.equal('UPSTREAM_TIMEOUT');
    });

    it('returns 502 when the ai-service is unreachable', async () => {
      app = createApp({ aiServiceUrl: 'http://127.0.0.1:1', rateLimitPerMinute: 100 });
      const res = await request(app).post('/api/chat/stream').send({ message: 'hi' });
      expect(res.status).to.equal(502);
      expect(res.body.error.code).to.equal('UPSTREAM_UNAVAILABLE');
    });
  });

  describe('upstream failures', () => {
    it('maps an unreachable ai-service to UPSTREAM_UNAVAILABLE', async () => {
      app = createApp({ aiServiceUrl: 'http://127.0.0.1:1' });
      const res = await request(app).post('/api/chat').send({ message: 'hi' });
      expect(res.status).to.equal(502);
      expect(res.body.error).to.include({ code: 'UPSTREAM_UNAVAILABLE', retryable: true });
      const s = await request(app).get(`/api/sessions/${SID}`);
      expect(s.status).to.equal(502);
    });

    it('maps a slow ai-service to UPSTREAM_TIMEOUT', async () => {
      await setup({ 'POST /v1/chat': (req, res) => setTimeout(() => json(res, 200, RESPONSE), 300) },
        { upstreamTimeoutMs: 50 });
      const res = await request(app).post('/api/chat').send({ message: 'hi' });
      expect(res.status).to.equal(504);
      expect(res.body.error.code).to.equal('UPSTREAM_TIMEOUT');
    });

    it('rejects a non-JSON upstream body', async () => {
      await setup({ 'POST /v1/chat': (req, res) => { res.writeHead(200); res.end('<html>'); } });
      const res = await request(app).post('/api/chat').send({ message: 'hi' });
      expect(res.status).to.equal(502);
    });
  });

  describe('health', () => {
    it('reports itself and the ai-service', async () => {
      await setup();
      const res = await request(app).get('/health');
      expect(res.body).to.deep.equal({ status: 'ok', service: 'gateway', ai_service: 'ok' });
    });

    it('reports the ai-service as down', async () => {
      app = createApp({ aiServiceUrl: 'http://127.0.0.1:1' });
      expect((await request(app).get('/health')).body.ai_service).to.equal('down');
      await setup({ 'GET /health': (req, res) => json(res, 500, {}) });
      expect((await request(app).get('/health')).body.ai_service).to.equal('down');
    });
  });

  describe('CORS and config', () => {
    it('answers preflight when CORS_ORIGIN is set', async () => {
      await setup({}, { corsOrigin: 'http://localhost:5173' });
      const res = await request(app).options('/api/chat');
      expect(res.status).to.equal(204);
      expect(res.headers['access-control-allow-origin']).to.equal('http://localhost:5173');
    });

    it('loads config from the environment with defaults', () => {
      expect(loadConfig({})).to.include({ port: 3000, aiServiceUrl: 'http://localhost:8000', rateLimitPerMinute: 20 });
      expect(loadConfig({ AI_SERVICE_URL: 'http://ai:8000/', RATE_LIMIT_PER_MINUTE: '5' }))
        .to.include({ aiServiceUrl: 'http://ai:8000', rateLimitPerMinute: 5 });
    });

    it('builds error bodies with retry semantics', () => {
      expect(errorBody('RATE_LIMITED', 'm')).to.deep.equal({ code: 'RATE_LIMITED', message: 'm', retryable: true, request_id: null });
      expect(errorBody('WHATEVER', 'm').retryable).to.equal(true);
    });
  });
});
