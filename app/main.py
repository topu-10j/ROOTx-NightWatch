"""FastAPI entry point owned by Topu."""

import asyncio

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import compiler, ledger, pipeline, rule_engine
from .builtin_facts import resolve_facts
from .contracts import HealthResponse, SessionServices, ValidationError
from .history import HistoryStore
from .session import SessionRegistry
from .validation import parse_event


def create_app(services: SessionServices | None = None) -> FastAPI:
    if services is None:
        services = SessionServices(
            compile_ruleset=compiler.compile_ruleset,
            referenced_facts=rule_engine.referenced_facts,
            evaluate=rule_engine.evaluate,
            resolve_facts=resolve_facts,
            new_history=HistoryStore,
            init_ledger=ledger.init_ledger,
            process_event=pipeline.process_event,
        )
    registry = SessionRegistry(services)
    app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/health", status_code=200)
    async def health() -> HealthResponse:
        return {"status": "ok"}

    @app.post("/decide")
    async def decide(request: Request) -> JSONResponse:
        try:
            deadline = asyncio.get_running_loop().time() + 7.9
            async with asyncio.timeout_at(deadline):
                status, body = await registry.submit(
                    parse_event(await request.body()), request_deadline=deadline,
                )
        except ValidationError as error:
            return JSONResponse({"error": error.code}, status_code=400)
        except TimeoutError:
            return JSONResponse({"error": "REQUEST_TIMEOUT"}, status_code=504)
        return JSONResponse(body, status_code=status)

    return app


app = create_app()
