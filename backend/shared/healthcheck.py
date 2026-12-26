"""Container health check: python -m backend.shared.healthcheck PORT [PATH]"""
import sys
from urllib.request import urlopen

if __name__ == "__main__":
    path = sys.argv[2] if len(sys.argv) > 2 else "/health"
    try:
        urlopen(f"http://127.0.0.1:{sys.argv[1]}{path}", timeout=4).close()
    except OSError as error:
        sys.exit(str(error))
