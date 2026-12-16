import uvicorn

from goosebit import app
from goosebit.settings import config


def main() -> None:
    ssl = config.ssl
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=config.port,
        ssl_certfile=ssl.certfile if ssl else None,
        ssl_keyfile=ssl.keyfile if ssl else None,
    )


if __name__ == "__main__":
    main()
