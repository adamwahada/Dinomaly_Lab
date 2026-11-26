"""Assemble the API routers. The fallback (unknown /api paths) must stay last."""

from __future__ import annotations

from fastapi import APIRouter

from backend.app.api.routes import (
    assets, auth, checkpoints, clients, dataset_images, datasets, evaluations, events, fallback, health, logs, queue, sessions, training,
    uploads, users, visualizations,
)

api_router = APIRouter()
for module in (health, auth, users, clients, assets, logs, dataset_images, datasets, uploads, training, queue, evaluations, sessions,
               checkpoints, visualizations, events, fallback):
    api_router.include_router(module.router)
