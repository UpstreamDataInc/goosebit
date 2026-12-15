from __future__ import annotations

from fastapi import APIRouter

from goosebit.api.v1.devices.device import routes

router = APIRouter(prefix="/{dev_id}")

router.add_api_route(
    "/log",
    routes.device_logs,
    methods=["GET"],
    dependencies=[routes.read_access],
    name="bff_device_logs",
)
