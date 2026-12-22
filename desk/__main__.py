"""Start the platform:  python -m desk"""

import logging
import os

import uvicorn

from .app import create_app

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    port = int(os.getenv("PORT", "8002"))
    print(f"\n  Your platform:  http://localhost:{port}\n  Stop with Ctrl+C\n")
    uvicorn.run(create_app(), host=os.getenv("HOST", "127.0.0.1"), port=port, log_level="warning")
