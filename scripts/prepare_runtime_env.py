"""GitHub-runner-only environment writer; uses only the Python standard library."""

import os
import re
import sys
from pathlib import Path


def write_environment(path: Path, source: dict[str, str]) -> None:
    values = {
        key: source.get(key, "")
        for key in (
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_USER_ID",
            "CLOUDFLARE_API_KEY",
            "CLOUDFLARE_ACCOUNT_ID",
            "MONGODB_URI",
        )
    }
    if any(not value.strip() for value in values.values()):
        raise ValueError("Missing required runtime secret")
    if not re.fullmatch(r"[1-9]\d*", values["TELEGRAM_USER_ID"]):
        raise ValueError("Invalid user ID")
    if not re.fullmatch(r"[a-fA-F0-9]{32}", values["CLOUDFLARE_ACCOUNT_ID"]):
        raise ValueError("Invalid account ID")
    if not values["MONGODB_URI"].startswith(("mongodb://", "mongodb+srv://")):
        raise ValueError("Invalid database URI")
    image, sha = source.get("IMAGE_REF", ""), source.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or not re.fullmatch(
        rf"ghcr\.io/[a-z0-9._-]+/eattrack:{sha}@sha256:[a-f0-9]{{64}}", image
    ):
        raise ValueError("Expected an immutable image of this commit")
    values.update(
        {
            "CLOUDFLARE_MODEL": source.get("CLOUDFLARE_MODEL") or "@cf/zai-org/glm-4.7-flash",
            "CLOUDFLARE_TEMPERATURE": "0.2",
            "AI_REQUEST_TIMEOUT_SECONDS": "30",
            "MONGODB_DATABASE": source.get("MONGODB_DATABASE") or "eattrack",
            "TIMEZONE": source.get("TIMEZONE") or "Europe/Budapest",
            "NUDGE_TIMES": source.get("NUDGE_TIMES") or "14:00,21:00",
            "LOG_LEVEL": "INFO",
            "APP_IMAGE": image,
            "IMAGE_TAG": sha,
        }
    )
    if any(any(char in value for char in "\n\r\x00") for value in values.values()):
        raise ValueError("Runtime values must be single-line")
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    path.chmod(0o600)


if __name__ == "__main__":
    try:
        write_environment(Path(sys.argv[1]), dict(os.environ))
    except (OSError, ValueError, IndexError):
        print("Environment preparation failed; check required secrets.", file=sys.stderr)
        raise SystemExit(1) from None
