"""Start the app:  python -m autocare"""

import logging
import os

import uvicorn

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    port = int(os.getenv("PORT", "8001"))
    print(f"\n  Customer chat:  http://localhost:{port}\n  Team page:      http://localhost:{port}/team\n"
          "  Stop with Ctrl+C\n")
    uvicorn.run("autocare.api:app", host="127.0.0.1", port=port, log_level="warning")
