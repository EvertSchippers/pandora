"""``python -m pandora_server``: serve on 0.0.0.0:8080."""

from __future__ import annotations

import logging
import os

import uvicorn


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("PANDORA_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    uvicorn.run(
        "pandora_server.main:app",
        host=os.environ.get("PANDORA_HOST", "0.0.0.0"),
        port=int(os.environ.get("PANDORA_PORT", "8080")),
        log_level="info",
        timeout_graceful_shutdown=5,
    )


if __name__ == "__main__":
    main()
