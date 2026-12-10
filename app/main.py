"""FastAPI entry point owned by Topu."""

from fastapi import FastAPI

from .contracts import HealthResponse

app = FastAPI(title="Night Watch", docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health", status_code=200)
async def health() -> HealthResponse:
    return {"status": "ok"}
