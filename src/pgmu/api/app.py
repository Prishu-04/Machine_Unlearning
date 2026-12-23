"""FastAPI application factory. Phase 1 exposes a health endpoint only."""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel

from pgmu import __version__
from pgmu.core.config import Settings

logger = logging.getLogger(__name__)

# Honest status of each component. Update this table in the phase that implements one.
COMPONENT_STATUS: dict[str, str] = {
    "config": "IMPLEMENTED",
    "logging": "IMPLEMENTED",
    "domain_types": "IMPLEMENTED",
    "synthetic_data": "IMPLEMENTED",
    "storage": "PARTIAL: no repositories for adapters, deletion requests, manifests or audit events",
    "provenance": "PARTIAL: artifacts and cache entries; adapter lineage not queried yet",
    "retrieval": "PARTIAL: user-scoped brute-force search; default embedder is a non-semantic test backend",
    "cache": "PARTIAL: entries with source facts and user-scoped lookup; no invalidation yet",
    "adapters": "NOT IMPLEMENTED",
    "deletion": "NOT IMPLEMENTED",
    "verification": "NOT IMPLEMENTED",
    "reporting": "NOT IMPLEMENTED",
}


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
    mode: Literal["A", "B", "C"]
    adapter_training_enabled: bool
    components: dict[str, str]


def build_health(settings: Settings) -> HealthResponse:
    return HealthResponse(
        status="ok",
        version=__version__,
        mode=settings.mode,
        adapter_training_enabled=settings.adapter.training_enabled,
        components=dict(COMPONENT_STATUS),
    )


def create_app(settings: Settings) -> FastAPI:
    app = FastAPI(
        title="PGMU",
        version=__version__,
        description="Provenance-Guided Modular Unlearning (research prototype, synthetic data only).",
    )
    app.state.settings = settings

    @app.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return build_health(settings)

    logger.info(
        "app_created",
        extra={"mode": settings.mode, "adapter_training_enabled": settings.adapter.training_enabled},
    )
    return app
