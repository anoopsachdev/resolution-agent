"""FastAPI app.  Run:  uvicorn app.main:app --port 8000   (from ai-service/)

Internal API, called only by the gateway (never by the browser):
  POST /v1/chat            one turn, JSON response
  POST /v1/chat/stream     one turn, Server-Sent Events (status updates, then the final response)
  GET  /v1/sessions/{id}   the conversation so far
  GET  /health             liveness + dependencies
"""

import asyncio
import json
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Settings, build_model
from .contract import RETRYABLE, ChatRequest, ChatResponse, ErrorCode, SessionView
from .service import AgentService, ServiceError
from .sessions import InMemorySessionStore

HEARTBEAT_SECONDS = 15.0


def error_payload(code: ErrorCode, message: str, request_id: str | None) -> tuple[int, dict]:
    retryable, http = RETRYABLE[code]
    return http, {"error": {"code": code.value, "message": message, "retryable": retryable, "request_id": request_id}}


def sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def create_app(settings: Settings | None = None, model=None, store=None) -> FastAPI:
    settings = settings or Settings.from_env()
    model = model or build_model(settings)
    store = store or InMemorySessionStore(settings.session_ttl_seconds)
    service = AgentService(model, store, settings)

    app = FastAPI(title="resolution-agent ai-service", version="0.2.0")
    app.state.service = service
    app.state.settings = settings

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        rid = request.headers.get("x-request-id") or str(uuid.uuid4())
        request.state.request_id = rid
        response = await call_next(request)
        response.headers["x-request-id"] = rid
        return response

    def rid(request: Request) -> str | None:
        return getattr(request.state, "request_id", None)

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError):
        status, body = error_payload(exc.code, exc.message, rid(request))
        return JSONResponse(body, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        detail = "; ".join(f"{'.'.join(str(p) for p in e['loc'][1:]) or 'body'}: {e['msg']}" for e in exc.errors())
        status, body = error_payload(ErrorCode.VALIDATION_ERROR, detail or "Invalid request.", rid(request))
        return JSONResponse(body, status_code=status)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        code = ErrorCode.NOT_FOUND if exc.status_code in (404, 405) else ErrorCode.INTERNAL_ERROR
        status, body = error_payload(code, str(exc.detail), rid(request))
        return JSONResponse(body, status_code=exc.status_code if exc.status_code in (404, 405) else status)

    @app.get("/health")
    async def health():
        return {"status": "ok", "service": "ai-service", "model_backend": settings.model_backend,
                "session_store": getattr(store, "kind", "memory"), "session_store_ok": store.ping()}

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest):
        return await service.run_turn(req)

    @app.post("/v1/chat/stream")
    async def chat_stream(req: ChatRequest, request: Request):
        conv = service.prepare(req)  # unknown session -> JSON 404 before the stream opens
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        request_id = rid(request)

        def on_event(event: dict):
            # Called from the agent's worker thread. Block until the event is queued on the
            # loop, so every status update is delivered before the final response.
            asyncio.run_coroutine_threadsafe(queue.put((event.pop("type"), event)), loop).result(timeout=5)

        async def run():
            try:
                resp = await service.run_turn(req, on_event, conv)
                await queue.put(("final", resp.model_dump(mode="json")))
            except ServiceError as exc:
                await queue.put(("error", error_payload(exc.code, exc.message, request_id)[1]["error"]))
            except Exception:  # pragma: no cover - defensive
                await queue.put(("error", error_payload(ErrorCode.INTERNAL_ERROR, "Unexpected error.", request_id)[1]["error"]))

        async def events():
            yield sse("session", {"session_id": conv.session_id})
            task = asyncio.create_task(run())
            try:
                while True:
                    try:
                        name, data = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    yield sse(name, data)
                    if name in ("final", "error"):
                        break
            finally:
                if not task.done():
                    await task  # let the turn finish so session state is saved consistently

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/v1/sessions/{session_id}", response_model=SessionView)
    async def get_session(session_id: uuid.UUID):
        return service.session_view(str(session_id))

    return app


app = create_app()
