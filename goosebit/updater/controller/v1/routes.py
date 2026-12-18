import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.requests import Request
from fastapi.responses import (
    FileResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)

from goosebit.audit import change, device_config, device_config_events, device_event
from goosebit.db.models import Device, Software, UpdateStateEnum
from goosebit.device_manager import DeviceManager, HandlingType, get_device
from goosebit.settings import config
from goosebit.storage import storage
from goosebit.updates import generate_chunk

from .schema import (
    ConfigDataSchema,
    FeedbackSchema,
    FeedbackStatusExecutionState,
    FeedbackStatusResultFinished,
)

logger = logging.getLogger("DDI API")

router = APIRouter(prefix="/v1")


@router.get("/{dev_id}")
async def polling(request: Request, device: Device = Depends(get_device)) -> dict[str, Any]:
    links: dict[str, dict[str, str]] = {}

    if device is None:
        raise HTTPException(404)

    sleep = config.poll_time

    if device.last_state == UpdateStateEnum.UNKNOWN:
        # device registration: force device to poll again in 10s. After registration, an update might be available
        sleep = "00:00:10"
        links["configData"] = {
            "href": str(
                request.url_for(
                    "config_data",
                    dev_id=device.id,
                )
            )
        }
        logger.info(f"Skip: registration required, device={device.id}")

    elif device.last_state == UpdateStateEnum.ERROR and not device.force_update:
        logger.info(f"Skip: device in error state, device={device.id}")

    else:
        # provide update if available. Note: this is also required while in state "running", otherwise swupdate
        # won't confirm a successful testing (might be a bug/problem in swupdate)
        handling_type, software = await DeviceManager.get_update(device)
        if handling_type != HandlingType.SKIP and software is not None:
            # claim a slot before handing out the link
            if await DeviceManager.try_claim_update_slot(device, config.max_concurrent_updates):
                links["deploymentBase"] = {
                    "href": str(
                        request.url_for(
                            "deployment_base",
                            dev_id=device.id,
                            action_id=software.id,
                        )
                    )
                }
                logger.info(f"Forced: update available, device={device.id}")
        else:
            plugin_sources = await DeviceManager.get_alt_src_updates(request, device)
            for handling_type, _ in plugin_sources:
                if handling_type == HandlingType.SKIP:
                    continue
                if await DeviceManager.try_claim_update_slot(device, config.max_concurrent_updates):
                    links["deploymentBase"] = {
                        "href": str(
                            request.url_for(
                                "deployment_base",
                                dev_id=device.id,
                                action_id=-1,  # custom plugin
                            )
                        )
                    }
                break

            # device holds a slot, but has nothing left to install (e.g. rollout paused): ask it to cancel
            if "deploymentBase" not in links and device.last_state in (
                UpdateStateEnum.RESERVED,
                UpdateStateEnum.RUNNING,
            ):
                links["cancelAction"] = {
                    "href": str(
                        request.url_for(
                            "cancel_action",
                            dev_id=device.id,
                            action_id=0,
                        )
                    )
                }
                logger.info(f"Cancel: update no longer available, device={device.id}")
    return {
        "config": {"polling": {"sleep": sleep}},
        "_links": links,
    }


@router.put("/{dev_id}/configData")
async def config_data(_: Request, cfg: ConfigDataSchema, device: Device = Depends(get_device)) -> dict[str, bool | str]:
    before = device_config(device)
    await DeviceManager.update_config_data(device, **cfg.data)
    await device_config_events(device, before)
    logger.info(f"Updating config data, device={device.id}")
    return {"success": True, "message": "Updated swupdate data."}


@router.get("/{dev_id}/deploymentBase/{action_id}")
async def deployment_base(
    request: Request,
    action_id: int,
    device: Device = Depends(get_device),
) -> dict[str, Any] | None:
    handling_type, software = await DeviceManager.get_update(device)

    logger.info(f"Request deployment base, device={device.id}")
    if not handling_type == HandlingType.SKIP:
        return {
            "id": str(action_id),
            "deployment": {
                "download": str(handling_type),
                "update": str(handling_type),
                "chunks": [chunk.model_dump(by_alias=True) for chunk in (await generate_chunk(request, device))],
            },
        }
    else:
        plugin_sources = await DeviceManager.get_alt_src_updates(request, device)
        for handling_type, chunk in plugin_sources:
            if handling_type == HandlingType.SKIP or chunk is None:
                continue
            return {
                "id": str(action_id),
                "deployment": {
                    "download": str(handling_type),
                    "update": str(handling_type),
                    "chunks": [chunk.model_dump(by_alias=True)],
                },
            }
    return None


async def _version(action_id: int) -> str | None:
    software = await Software.get_or_none(id=action_id)
    return software.version if software else None


@router.post("/{dev_id}/deploymentBase/{action_id}/feedback")
async def deployment_feedback(
    _: Request, data: FeedbackSchema, action_id: int, device: Device = Depends(get_device)
) -> dict[str, str]:
    previous_state = device.last_state  # audit events are logged once per state change
    if data.status.execution == FeedbackStatusExecutionState.PROCEEDING:
        if device and device.last_state != UpdateStateEnum.RUNNING:
            software = await Software.get_or_none(id=action_id)
            await DeviceManager.deployment_action_start(device, software)
            await DeviceManager.update_device_state(device, UpdateStateEnum.RUNNING)
            if previous_state != device.last_state:
                await device_event(device, "device.update_started", await _version(action_id))

        logger.debug(f"Installation in progress, device={device.id}")

    elif data.status.execution == FeedbackStatusExecutionState.CLOSED:
        await DeviceManager.update_force_update(device, False)

        reported_software = await Software.get_or_none(id=action_id)

        # From hawkBit docu: DDI defines also a status NONE which will not be interpreted by the update server
        # and handled like SUCCESS.
        if data.status.result.finished in [FeedbackStatusResultFinished.SUCCESS, FeedbackStatusResultFinished.NONE]:
            await DeviceManager.deployment_action_success(device)
            await DeviceManager.update_device_state(device, UpdateStateEnum.FINISHED)

            rollout = await DeviceManager.get_rollout(device)
            if rollout and previous_state != UpdateStateEnum.FINISHED:  # repeated feedback counts once
                if rollout.software == reported_software:
                    rollout.success_count += 1
                    await rollout.save()
                else:
                    # edge case where device update mode got changed while update was running
                    logging.warning(
                        f"Updating rollout success stats failed, action_id={action_id}, device={device.id}"
                        # noqa: E501
                    )

            old_version = device.sw_version
            if reported_software:
                await DeviceManager.update_sw_version(device, reported_software.version)

            software_version = reported_software.version if reported_software else None
            if previous_state != device.last_state:
                detail = change(old_version, software_version) if software_version else None
                await device_event(device, "device.update_finished", detail)
            logger.debug(f"Installation successful, software={software_version}, device={device.id}")

        elif data.status.result.finished == FeedbackStatusResultFinished.FAILURE:
            await DeviceManager.update_device_state(device, UpdateStateEnum.ERROR)

            rollout = await DeviceManager.get_rollout(device)
            if rollout and previous_state != UpdateStateEnum.ERROR:
                if rollout.software == reported_software:
                    rollout.failure_count += 1
                    await rollout.save()
                else:
                    # edge case where device update mode got changed while update was running
                    logging.warning(
                        f"Updating rollout failure stats failed, action_id={action_id}, device={device.id}"
                        # noqa: E501
                    )

            software_version = reported_software.version if reported_software else None
            if previous_state != device.last_state:
                await device_event(device, "device.update_failed", software_version)
            logger.debug(f"Installation failed, software={software_version}, device={device.id}")
    else:
        logging.error(f"Device reported unhandled execution state, state={data.status.execution}, device={device.id}")

    try:
        log = data.status.details
        if log is not None:
            await DeviceManager.update_log(device, "\n".join(log))
    except AttributeError:
        logging.warning(f"No details to update device update log, device={device.id}")

    return {"id": str(action_id)}


@router.get("/{dev_id}/cancelAction/{action_id}")
async def cancel_action(_: Request, action_id: int, device: Device = Depends(get_device)) -> dict[str, Any]:
    logger.info(f"Request cancel action, device={device.id}")
    return {"id": str(action_id), "cancelAction": {"stopId": str(action_id)}}


@router.post("/{dev_id}/cancelAction/{action_id}/feedback")
async def cancel_action_feedback(
    _: Request, data: FeedbackSchema, action_id: int, device: Device = Depends(get_device)
) -> dict[str, str]:
    previous_state = device.last_state
    if device.last_state not in (UpdateStateEnum.RESERVED, UpdateStateEnum.RUNNING):
        logger.warning(f"Cancellation ignored, no update in progress, device={device.id}")
    elif data.status.execution == FeedbackStatusExecutionState.CLOSED and data.status.result.finished in [
        FeedbackStatusResultFinished.SUCCESS,
        FeedbackStatusResultFinished.NONE,
    ]:
        await DeviceManager.update_device_state(device, UpdateStateEnum.CANCELED)
        if previous_state != device.last_state:
            await device_event(device, "device.update_canceled")
        logger.info(f"Cancellation acknowledged, device={device.id}")
    else:
        logger.warning(
            f"Cancellation not acknowledged, state={data.status.execution}, "
            f"result={data.status.result.finished}, device={device.id}"
        )

    if data.status.details:
        await DeviceManager.update_log(device, "\n".join(data.status.details))

    return {"id": str(action_id)}


@router.head("/{dev_id}/download")
async def download_artifact_head(_: Request, device: Device = Depends(get_device)) -> Response:
    handling_type, software = await DeviceManager.get_update(device)
    if software is None:
        raise HTTPException(404)

    response = Response()
    response.headers["Content-Length"] = str(software.size)
    return response


@router.get("/{dev_id}/download")
async def download_artifact(request: Request, device: Device = Depends(get_device)) -> Response:
    handling_type, software = await DeviceManager.get_update(device)
    if software is None:
        raise HTTPException(404)

    if software.local:
        return FileResponse(
            software.path,
            media_type="application/octet-stream",
            filename=software.path.name,
        )

    try:
        url = await storage.get_download_url(software.uri)
        return RedirectResponse(url=url)
    except ValueError:
        # Fallback to streaming if redirect fails.
        headers = {"Content-Disposition": f"attachment; filename={software.path.name}", "Accept-Ranges": "bytes"}
        # swupdate resumes a stalled download with "Range: bytes=N-"; other ranges get the whole file
        match = re.fullmatch(r"bytes=(\d+)-", request.headers.get("Range", ""))
        start = int(match[1]) if match else 0
        if match:
            if start >= software.size:
                raise HTTPException(416, headers={"Content-Range": f"bytes */{software.size}"})
            headers["Content-Range"] = f"bytes {start}-{software.size - 1}/{software.size}"
        return StreamingResponse(
            storage.get_file_stream(software.uri, start),
            status_code=206 if match else 200,
            media_type="application/octet-stream",
            headers=headers,
        )
