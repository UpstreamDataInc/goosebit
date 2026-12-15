"""Move existing SSO account links to a replacement OAuth client."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

from tortoise.exceptions import IntegrityError
from tortoise.transactions import in_transaction

from goosebit import db
from goosebit.db.models import User
from goosebit.settings import config
from goosebit.settings.schema import SSOSettings


async def migrate_sso_client(
    settings: SSOSettings, new_client_id: str, subjects: list[str], *, allow_partial: bool = False
) -> list[str]:
    if not new_client_id.strip() or new_client_id == settings.client_id:
        raise ValueError("Specify a different OAuth client ID")
    if not subjects or len(set(subjects)) != len(subjects):
        raise ValueError("Specify a non-empty list of distinct subjects")

    replacement = settings.model_copy(update={"client_id": new_client_id})
    migrated = set()
    try:
        async with in_transaction():
            for subject in subjects:
                new_identity = replacement.identity_for_subject(subject)
                updated = await User.filter(sso_identity=settings.identity_for_subject(subject)).update(
                    sso_identity=new_identity
                )
                if not updated:
                    raise ValueError(f"No existing account links to subject {subject!r} on the configured client")
                migrated.add(new_identity)

            # An unmatched hash cannot identify the client that created the link.
            links = (
                await User.filter(sso_identity__isnull=False)
                .order_by("username")
                .values_list("username", "sso_identity")
            )
            omitted = [username for username, identity in links if identity not in migrated]
            if omitted and not allow_partial:
                raise ValueError(
                    f"Linked accounts omitted: {omitted!r}. Include their subjects or pass --allow-partial."
                )
    except IntegrityError as exc:
        raise ValueError("An account already uses one of these subjects on the replacement client") from exc
    return omitted


async def _migrate(new_client_id: str, subjects: list[str], *, allow_partial: bool) -> list[str]:
    if config.sso is None:
        raise ValueError("Configure SSO with the current OAuth client before migrating")
    try:
        if not await db.init():
            raise ValueError("The configured database is unavailable or has not been migrated")
        return await migrate_sso_client(config.sso, new_client_id, subjects, allow_partial=allow_partial)
    finally:
        await db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("new_client_id")
    parser.add_argument("subjects_file", type=Path, help="JSON array of unchanged OIDC subject strings")
    parser.add_argument("--allow-partial", action="store_true", help="Proceed if the file omits linked accounts")
    args = parser.parse_args()
    try:
        subjects = json.loads(args.subjects_file.read_text(encoding="utf-8"))
        if not isinstance(subjects, list) or any(
            not isinstance(subject, str) or not 0 < len(subject) <= 255 or not subject.isascii() for subject in subjects
        ):
            raise ValueError("Expected a JSON array of OIDC subject strings")
        omitted = asyncio.run(_migrate(args.new_client_id, subjects, allow_partial=args.allow_partial))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    if omitted:
        print(f"Linked accounts omitted: {omitted!r}", file=sys.stderr)
    print(f"Migrated {len(subjects)} SSO account links.")


if __name__ == "__main__":
    main()
