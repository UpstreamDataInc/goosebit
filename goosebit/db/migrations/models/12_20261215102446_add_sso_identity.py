from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "user" ADD "sso_identity" VARCHAR(64);
        CREATE UNIQUE INDEX "uid_user_sso_ide_c6924e" ON "user" ("sso_identity");"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        DROP INDEX IF EXISTS "uid_user_sso_ide_c6924e";
        ALTER TABLE "user" DROP COLUMN "sso_identity";"""


MODELS_STATE = (
    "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"
)
