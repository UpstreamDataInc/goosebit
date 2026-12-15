from aiocache import caches

from goosebit.api.telemetry.metrics import users_count
from goosebit.db.models import User
from goosebit.settings import PWD_CXT  # type: ignore[attr-defined]


async def create_user(username: str, password: str, permissions: list[str]) -> User:
    return await UserManager.setup_user(username=username, hashed_pwd=PWD_CXT.hash(password), permissions=permissions)


async def create_initial_user(username: str, hashed_pwd: str) -> User:
    return await UserManager.setup_user(username=username, hashed_pwd=hashed_pwd, permissions=["*"])


class UserManager:
    @staticmethod
    async def invalidate_user(username: str) -> None:
        await caches.get("default").delete(username)

    @staticmethod
    async def save_user(user: User, update_fields: list[str]) -> None:
        await user.save(update_fields=update_fields)
        await UserManager.invalidate_user(user.username)

    @staticmethod
    async def update_enabled(user: User, enabled: bool) -> None:
        user.enabled = enabled
        await UserManager.save_user(user, update_fields=["enabled"])

    @classmethod
    async def setup_user(cls, username: str, hashed_pwd: str, permissions: list[str]) -> User:
        user = (
            await User.get_or_create(
                username=username,
                defaults={
                    "hashed_pwd": hashed_pwd,
                    "permissions": permissions,
                },
            )
        )[0]
        await cls.refresh_count()
        return user  # type: ignore[no-any-return]

    @staticmethod
    async def get_user(username: str) -> User:
        cache = caches.get("default")
        user = await cache.get(username)
        if user:
            return user  # type: ignore[no-any-return]

        user = await User.get_or_none(username=username)
        if user is not None:
            result = await cache.set(user.username, user, ttl=600)
            assert result, "user being cached"

        return user  # type: ignore[no-any-return]

    @classmethod
    async def delete_users(cls, usernames: list[str]) -> None:
        await User.filter(username__in=usernames).delete()
        for username in usernames:
            await cls.invalidate_user(username)
        await cls.refresh_count()

    @staticmethod
    async def refresh_count() -> None:
        users_count.set(await User.all().count())
