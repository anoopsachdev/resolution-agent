// API gateway. The browser talks only to this service; it forwards to the ai-service.
import { randomUUID } from 'node:crypto';
import express from 'express';
import { rateLimit } from 'express-rate-limit';

import { errorBody, ERRORS, sendError } from './errors.js';
import { isUuid, validateChatRequest } from './validation.js';

const SSE_HEADERS = {
  'Content-Type': 'text/event-stream; charset=utf-8',
  'Cache-Control': 'no-cache, no-transform',
  Connection: 'keep-alive',
  'X-Accel-Buffering': 'no',
};

export function loadConfig(env = process.env) {
  return {
    port: Number(env.PORT ?? 3000),
    aiServiceUrl: (env.AI_SERVICE_URL ?? 'http://localhost:8000').replace(/\/$/, ''),
    upstreamTimeoutMs: Number(env.UPSTREAM_TIMEOUT_MS ?? 35000),
    rateLimitPerMinute: Number(env.RATE_LIMIT_PER_MINUTE ?? 20),
    rateLimitWindowMs: Number(env.RATE_LIMIT_WINDOW_MS ?? 60000),
    trustProxy: env.TRUST_PROXY ?? 'loopback',
    corsOrigin: env.CORS_ORIGIN ?? '',
  };
}

const silentLogger = { info() {}, warn() {}, error() {} };

export function createApp(options = {}) {
  const config = { ...loadConfig({}), ...options };
  const fetchImpl = options.fetch ?? globalThis.fetch;
  const log = options.logger ?? silentLogger;
  const metrics = options.metrics ?? null;

  const app = express();
  app.disable('x-powered-by');
  app.set('trust proxy', config.trustProxy);

  // Request ID: accept the caller's, or create one; passed on to the ai-service and logs.
  app.use((req, res, next) => {
    const incoming = req.get('x-request-id');
    res.locals.requestId = incoming && incoming.length <= 128 ? incoming : randomUUID();
    res.set('X-Request-Id', res.locals.requestId);
    const started = process.hrtime.bigint();
    res.on('finish', () => {
      const ms = Number(process.hrtime.bigint() - started) / 1e6;
      metrics?.recordRequest(req.route?.path ?? req.path, res.statusCode, ms, req.method);
      log.info({ msg: 'request', request_id: res.locals.requestId, method: req.method,
        path: req.path, status: res.statusCode, duration_ms: Math.round(ms * 10) / 10,
        session_id: res.locals.sessionId });
    });
    next();
  });

  if (config.corsOrigin) {
    app.use((req, res, next) => {
      res.set('Access-Control-Allow-Origin', config.corsOrigin);
      res.set('Vary', 'Origin');
      res.set('Access-Control-Allow-Headers', 'Content-Type, X-Request-Id');
      res.set('Access-Control-Expose-Headers', 'X-Request-Id, Retry-After');
      if (req.method === 'OPTIONS') return res.sendStatus(204);
      return next();
    });
  }

  app.use(express.json({ limit: '16kb' }));

  const chatLimiter = rateLimit({
    windowMs: config.rateLimitWindowMs,
    limit: config.rateLimitPerMinute,
    standardHeaders: 'draft-7',
    legacyHeaders: false,
    handler: (req, res) => {
      metrics?.recordRateLimited();
      res.set('Retry-After', String(Math.ceil(config.rateLimitWindowMs / 1000)));
      sendError(res, 'RATE_LIMITED', 'Too many messages. Please wait a moment and try again.');
    },
  });

  const upstreamHeaders = (res) => ({
    'Content-Type': 'application/json',
    'X-Request-Id': res.locals.requestId,
  });

  function validated(req, res) {
    const { value, error } = validateChatRequest(req.body);
    if (error) {
      sendError(res, 'VALIDATION_ERROR', error);
      return null;
    }
    res.locals.sessionId = value.session_id;
    return value;
  }

  function upstreamFailure(res, err) {
    const timedOut = err?.name === 'TimeoutError' || err?.name === 'AbortError';
    log.warn({ msg: 'upstream_error', request_id: res.locals.requestId, error: String(err) });
    return timedOut
      ? ['UPSTREAM_TIMEOUT', 'The assistant took too long to respond.']
      : ['UPSTREAM_UNAVAILABLE', 'The assistant is unavailable right now.'];
  }

  async function relayJson(res, upstream) {
    const text = await upstream.text();
    try {
      const body = JSON.parse(text);
      if (body?.session_id) res.locals.sessionId = body.session_id;
      res.status(upstream.status).json(body);
    } catch {
      sendError(res, 'UPSTREAM_UNAVAILABLE', 'The assistant returned an invalid response.');
    }
  }

  // --- routes -----------------------------------------------------------------

  app.get('/health', async (req, res) => {
    let aiService = 'down';
    try {
      const r = await fetchImpl(`${config.aiServiceUrl}/health`, { signal: AbortSignal.timeout(2000) });
      aiService = r.ok ? 'ok' : 'down';
    } catch {
      aiService = 'down';
    }
    res.json({ status: 'ok', service: 'gateway', ai_service: aiService });
  });

  app.post('/api/chat', chatLimiter, async (req, res) => {
    const body = validated(req, res);
    if (!body) return;
    try {
      const upstream = await fetchImpl(`${config.aiServiceUrl}/v1/chat`, {
        method: 'POST', headers: upstreamHeaders(res), body: JSON.stringify(body),
        signal: AbortSignal.timeout(config.upstreamTimeoutMs),
      });
      await relayJson(res, upstream);
    } catch (err) {
      sendError(res, ...upstreamFailure(res, err));
    }
  });

  app.post('/api/chat/stream', chatLimiter, async (req, res) => {
    const body = validated(req, res);
    if (!body) return;

    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(new DOMException('timeout', 'TimeoutError')), config.upstreamTimeoutMs);
    res.on('close', () => { if (!res.writableEnded) abort.abort(); }); // browser went away

    let upstream;
    try {
      upstream = await fetchImpl(`${config.aiServiceUrl}/v1/chat/stream`, {
        method: 'POST', headers: { ...upstreamHeaders(res), Accept: 'text/event-stream' },
        body: JSON.stringify(body), signal: abort.signal,
      });
    } catch (err) {
      clearTimeout(timer);
      return sendError(res, ...upstreamFailure(res, abort.signal.reason ?? err));
    }

    const type = upstream.headers.get('content-type') ?? '';
    if (!upstream.ok || !type.startsWith('text/event-stream')) {
      clearTimeout(timer);
      return relayJson(res, upstream); // errors before the stream opened are plain JSON
    }

    res.writeHead(200, { ...SSE_HEADERS, 'X-Request-Id': res.locals.requestId });
    res.flushHeaders?.();
    try {
      for await (const chunk of upstream.body) res.write(chunk);
    } catch (err) {
      if (!res.destroyed) {
        const [code, message] = upstreamFailure(res, abort.signal.reason ?? err);
        res.write(`event: error\ndata: ${JSON.stringify(errorBody(code, message, res.locals.requestId))}\n\n`);
      }
    } finally {
      clearTimeout(timer);
      res.end();
    }
  });

  app.get('/api/sessions/:id', async (req, res) => {
    if (!isUuid(req.params.id)) return sendError(res, 'VALIDATION_ERROR', 'session_id: must be a UUID');
    res.locals.sessionId = req.params.id;
    try {
      const upstream = await fetchImpl(`${config.aiServiceUrl}/v1/sessions/${req.params.id.toLowerCase()}`, {
        headers: upstreamHeaders(res), signal: AbortSignal.timeout(config.upstreamTimeoutMs),
      });
      await relayJson(res, upstream);
    } catch (err) {
      sendError(res, ...upstreamFailure(res, err));
    }
  });

  if (metrics) app.get('/metrics', (req, res) => res.json(metrics.snapshot()));

  app.use((req, res) => sendError(res, 'NOT_FOUND', `No route for ${req.method} ${req.path}`));

  // eslint-disable-next-line no-unused-vars
  app.use((err, req, res, next) => {
    if (err?.type === 'entity.parse.failed') return sendError(res, 'VALIDATION_ERROR', 'body: invalid JSON');
    if (err?.type === 'entity.too.large') return sendError(res, 'VALIDATION_ERROR', 'body: too large');
    log.error({ msg: 'unhandled_error', request_id: res.locals.requestId, error: String(err) });
    return sendError(res, 'INTERNAL_ERROR', 'Something went wrong.');
  });

  return app;
}

export { ERRORS };
