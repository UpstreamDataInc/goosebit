from __future__ import annotations

from enum import IntEnum
from typing import Any, Self, cast
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from anyio import Path
from tortoise import Model, fields
from tortoise.exceptions import ValidationError

from goosebit.api.telemetry.metrics import devices_count
from goosebit.settings import config
from goosebit.util.version import Version


class UpdateModeEnum(IntEnum):
    NONE = 0
    LATEST = 1
    PINNED = 2
    ROLLOUT = 3
    ASSIGNED = 4

    def __str__(self) -> str:
        return self.name.capitalize()

    @classmethod
    def from_str(cls, name: str) -> "UpdateModeEnum":
        try:
            return cls[name.upper()]
        except KeyError:
            return cls.NONE


class UpdateStateEnum(IntEnum):
    NONE = 0
    UNKNOWN = 1
    REGISTERED = 2
    RUNNING = 3
    ERROR = 4
    FINISHED = 5
    RESERVED = 6
    CANCELED = 7
    TIMEOUT = 8

    def __str__(self) -> str:
        return self.name.capitalize()

    @classmethod
    def from_str(cls, name: str) -> "UpdateStateEnum":
        try:
            return cls[name.upper()]
        except KeyError:
            return cls.NONE


class Tag(Model):  # type: ignore[misc]
    id = fields.IntField(primary_key=True)
    name = fields.CharField(max_length=255)


class Device(Model):  # type: ignore[misc]
    id = fields.CharField(max_length=255, primary_key=True)
    name = fields.CharField(max_length=255, null=True)
    assigned_software = fields.ForeignKeyField(
        "models.Software", related_name="assigned_devices", null=True, on_delete=fields.SET_NULL
    )
    running_software = fields.ForeignKeyField(
        "models.Software", related_name="running_devices", null=True, on_delete=fields.SET_NULL
    )
    force_update = fields.BooleanField(default=False)
    sw_version = fields.CharField(max_length=255, null=True)
    hardware = fields.ForeignKeyField("models.Hardware", related_name="devices")
    feed = fields.CharField(max_length=255, default="default", null=True)
    update_mode = fields.IntEnumField(UpdateModeEnum, default=UpdateModeEnum.ROLLOUT)
    last_state = fields.IntEnumField(UpdateStateEnum, default=UpdateStateEnum.UNKNOWN)
    progress = fields.IntField(null=True)
    last_log = fields.TextField(null=True)
    last_seen = fields.BigIntField(null=True)
    last_ip = fields.CharField(max_length=15, null=True)
    last_ipv6 = fields.CharField(max_length=40, null=True)
    auth_token = fields.CharField(max_length=32, null=True)
    tags = fields.ManyToManyField("models.Tag", related_name="devices", through="device_tags")

    async def save(self, *args: Any, **kwargs: Any) -> None:
        # ensure if using rollout that feed is set
        if self.update_mode == UpdateModeEnum.ROLLOUT:
            if self.feed is None:
                raise ValidationError("Feed must be set in order to use rollout.")
        # Check if the software is compatible with the hardware before saving
        if self.assigned_software and self.hardware:
            # Check if the assigned software is compatible with the hardware
            await self.fetch_related("assigned_software", "hardware")
            is_compatible = await self.assigned_software.compatibility.filter(id=self.hardware.id).exists()
            if not is_compatible:
                raise ValidationError("The assigned software is not compatible with the device's hardware.")

        is_new = self._saved_in_db is False
        await super().save(*args, **kwargs)
        if is_new:
            await self.notify_created()

    async def delete(self, *args: Any, **kwargs: Any) -> None:
        await super().delete(*args, **kwargs)
        await self.notify_deleted()

    @staticmethod
    async def notify_created() -> None:
        devices_count.set(await Device.all().count())

    @staticmethod
    async def notify_deleted() -> None:
        devices_count.set(await Device.all().count())


class Rollout(Model):  # type: ignore[misc]
    id = fields.IntField(primary_key=True)
    created_at = fields.DatetimeField(auto_now_add=True)
    name = fields.CharField(max_length=255, null=True)
    feed = fields.CharField(max_length=255, default="default")
    software = fields.ForeignKeyField("models.Software", related_name="rollouts", db_index=True)
    paused = fields.BooleanField(default=False)
    success_count = fields.IntField(default=0)
    failure_count = fields.IntField(default=0)
    max_timeouts = fields.IntField(null=True)


class Hardware(Model):  # type: ignore[misc]
    id = fields.IntField(primary_key=True)
    model = fields.CharField(max_length=255)
    revision = fields.CharField(max_length=255)


class SoftwareImageFormat(IntEnum):
    SWU = 0
    RAUC = 1

    def __str__(self) -> str:
        return self.name.upper()

    @classmethod
    def from_str(cls, name: str) -> "SoftwareImageFormat":
        try:
            return cls[name.upper()]
        except KeyError:
            return cls.SWU


class Software(Model):  # type: ignore[misc]
    id = fields.IntField(primary_key=True)
    created_at = fields.DatetimeField(auto_now_add=True, null=True)
    uri = fields.CharField(max_length=255)
    size = fields.BigIntField()
    hash = fields.CharField(max_length=255)
    version = fields.CharField(max_length=255)
    image_format = fields.IntEnumField(SoftwareImageFormat, default=SoftwareImageFormat.SWU)
    # callable, so the model description (and thereby migrations) does not depend on the configured value
    update_timeout = fields.IntField(default=lambda: config.default_update_timeout)
    compatibility = fields.ManyToManyField(
        "models.Hardware",
        related_name="softwares",
        through="software_compatibility",
    )

    @classmethod
    async def latest(cls, device: Device) -> Self | None:
        updates = await cls.filter(compatibility__devices__id=device.id)
        if len(updates) == 0:
            return None
        return cast(
            Self,
            sorted(
                updates,
                key=lambda x: Version.parse(x.version),
                reverse=True,
            )[0],
        )

    @property
    def path(self) -> Path:
        return Path(url2pathname(unquote(urlparse(self.uri).path)))

    @property
    def local(self) -> bool:
        return cast(bool, urlparse(self.uri).scheme == "file")

    @property
    def path_user(self) -> str:
        if self.local:
            return str(self.path.name)
        else:
            return cast(str, self.uri)

    @property
    def parsed_version(self) -> Version:
        return Version.parse(self.version)


class User(Model):  # type: ignore[misc]
    username = fields.CharField(max_length=255, primary_key=True, null=False)
    hashed_pwd = fields.CharField(max_length=255, null=False)
    permissions: fields.JSONField[list[str]] = fields.JSONField(default=[])
    enabled = fields.BooleanField(default=True)
    sso_identity = fields.CharField(max_length=64, null=True, unique=True)


class APIKey(Model):  # type: ignore[misc]
    id = fields.IntField(primary_key=True)
    name = fields.CharField(max_length=255)
    secret_hash = fields.CharField(max_length=64, unique=True)
    permissions: fields.JSONField[list[str]] = fields.JSONField(default=list)
    enabled = fields.BooleanField(default=True)
    last_used_at = fields.DatetimeField(null=True)

    class Meta:
        table = "api_key"


class AuditLog(Model):  # type: ignore[misc]
    id = fields.IntField(primary_key=True)
    created_at = fields.DatetimeField(auto_now_add=True, db_index=True)
    source = fields.CharField(max_length=8)  # "user", "api_key", "sso" or "device"
    # plain strings, not foreign keys: the history outlives the user, device or rollout
    actor = fields.CharField(max_length=255)
    action = fields.CharField(max_length=64)
    target = fields.CharField(max_length=255, null=True)
    detail = fields.TextField(null=True)

    class Meta:
        table = "audit_log"
        indexes = [("target", "created_at")]  # the history of one device, newest first
