"""Standalone runner for the KOSS ingestion API (testing only).

For the real KOSS-Lite bootstrap, import create_ingestion_router() into the
existing FastAPI app instead of running this file.

Run:
    KOSS_DB=./koss.db KOSS_CONNECTOR_TOKEN=dev-token \
        uvicorn main:app --host 127.0.0.1 --port 8788
"""
from fastapi import FastAPI

from ingestion import create_ingestion_router

app = FastAPI(title="KOSS-Lite Ingestion API (standalone)")
app.include_router(create_ingestion_router())


@app.get("/health")
def health() -> dict:
    return {"ok": True}
