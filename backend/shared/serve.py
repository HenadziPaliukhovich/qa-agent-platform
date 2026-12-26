"""Starts a service with JSON logs: python -m backend.shared.serve MODULE:APP PORT"""
import sys

import uvicorn

from backend.shared.logs import configure_logs

if __name__ == "__main__":
    configure_logs()
    # Behind a proxy FORWARDED_ALLOW_IPS says whose X-Forwarded-* headers count.
    uvicorn.run(
        sys.argv[1], host="0.0.0.0", port=int(sys.argv[2]), log_config=None, access_log=False,
        server_header=False, timeout_graceful_shutdown=10,
    )
