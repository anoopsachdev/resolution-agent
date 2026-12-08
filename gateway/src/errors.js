// Error envelope shared with the ai-service (docs/api-contract.md).
export const ERRORS = {
  VALIDATION_ERROR: { http: 400, retryable: false },
  SESSION_NOT_FOUND: { http: 404, retryable: false },
  NOT_FOUND: { http: 404, retryable: false },
  SESSION_BUSY: { http: 409, retryable: true },
  RATE_LIMITED: { http: 429, retryable: true },
  INTERNAL_ERROR: { http: 500, retryable: true },
  UPSTREAM_UNAVAILABLE: { http: 502, retryable: true },
  MODEL_UNAVAILABLE: { http: 503, retryable: true },
  UPSTREAM_TIMEOUT: { http: 504, retryable: true },
};

export function errorBody(code, message, requestId) {
  const spec = ERRORS[code] ?? ERRORS.INTERNAL_ERROR;
  return { code, message, retryable: spec.retryable, request_id: requestId ?? null };
}

export function sendError(res, code, message) {
  const spec = ERRORS[code] ?? ERRORS.INTERNAL_ERROR;
  res.status(spec.http).json({ error: errorBody(code, message, res.locals.requestId) });
}
