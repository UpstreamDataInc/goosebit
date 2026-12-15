import hashlib
import secrets
from datetime import datetime, timezone
from typing import Annotated

from fastapi import HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from tortoise.expressions import Q

from goosebit.db.models import APIKey

KEY_PREFIX = "gbk_"

api_bearer = HTTPBearer(
    scheme_name="BearerAuth",
    description="Enter an API key from Settings → API Keys. Swagger UI adds the Bearer prefix automatically.",
    auto_error=False,
)


def hash_key(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


async def create_api_key(name: str, permissions: list[str], enabled: bool) -> tuple[APIKey, str]:
    secret = KEY_PREFIX + secrets.token_urlsafe(32)
    key = await APIKey.create(name=name, permissions=permissions, enabled=enabled, secret_hash=hash_key(secret))
    return key, secret


async def authenticate_api_key(
    request: Request, credentials: Annotated[HTTPAuthorizationCredentials | None, Security(api_bearer)]
) -> None:
    if credentials is None or not credentials.credentials.startswith(KEY_PREFIX):
        return

    used_at = datetime.now(timezone.utc)
    key = await APIKey.get_or_none(secret_hash=hash_key(credentials.credentials), enabled=True)
    if key is None:
        raise HTTPException(401, "Invalid or disabled API key", headers={"WWW-Authenticate": "Bearer"})

    await APIKey.filter(id=key.id, enabled=True).filter(
        Q(last_used_at__isnull=True) | Q(last_used_at__lt=used_at)
    ).update(last_used_at=used_at)
    request.state.api_key = key
    request.scope["user"] = key
