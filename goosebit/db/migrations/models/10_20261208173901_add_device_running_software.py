from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "device" ADD "running_software_id" INT REFERENCES "software" ("id") ON DELETE SET NULL;"""


async def downgrade(db: BaseDBAsyncClient) -> str:
    return """
        ALTER TABLE "device" DROP COLUMN "running_software_id";"""


MODELS_STATE = (
    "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"
    "jMyoTLN9Yxke0b6o3sc+Yvaah3alie/gMFfJTm"
)
