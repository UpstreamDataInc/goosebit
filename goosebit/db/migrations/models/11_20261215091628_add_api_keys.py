from tortoise import BaseDBAsyncClient

RUN_IN_TRANSACTION = True


async def upgrade(db: BaseDBAsyncClient) -> str:
    if db.schema_generator.DIALECT == "postgres":
        id_type = "SERIAL PRIMARY KEY"
        permissions_type = "JSONB"
        enabled_type = "BOOL NOT NULL DEFAULT TRUE"
        timestamp_type = "TIMESTAMPTZ"
    else:
        id_type = "INTEGER PRIMARY KEY AUTOINCREMENT"
        permissions_type = "JSON"
        enabled_type = "INT NOT NULL DEFAULT 1"
        timestamp_type = "TIMESTAMP"
    return f"""
        CREATE TABLE "api_key" (
            "id" {id_type} NOT NULL,
            "name" VARCHAR(255) NOT NULL,
            "secret_hash" VARCHAR(64) NOT NULL UNIQUE,
            "permissions" {permissions_type} NOT NULL,
            "enabled" {enabled_type},
            "last_used_at" {timestamp_type}
        );
    """


async def downgrade(db: BaseDBAsyncClient) -> str:
    return 'DROP TABLE "api_key";'


MODELS_STATE = (
    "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"
)
