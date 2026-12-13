"""Local event-loop readiness heartbeat, independent of LLM uptime."""

import asyncio
import json
import os
import time
from pathlib import Path


class Health:
    def __init__(self, path: Path) -> None:
        self.path = path

    async def heartbeat(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        while True:
            temporary = self.path.with_suffix(".next")
            temporary.write_text(json.dumps({"heartbeat": time.monotonic()}), encoding="utf-8")
            temporary.replace(self.path)
            await asyncio.sleep(10)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


def healthy(path: Path) -> bool:
    try:
        heartbeat = json.loads(path.read_text(encoding="utf-8"))["heartbeat"]
        return 0 <= time.monotonic() - heartbeat <= 45
    except (OSError, ValueError, KeyError, TypeError):
        return False


if __name__ == "__main__":
    raise SystemExit(
        0 if healthy(Path(os.environ.get("HEALTH_STATE_PATH", "/tmp/eattrack/health.json"))) else 1
    )
