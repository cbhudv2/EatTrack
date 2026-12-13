"""GitHub-runner-only environment writer; uses only the Python standard library."""

import os
import re
import sys
from pathlib import Path


def write_environment(path: Path, source: dict[str, str]) -> None:
    values = {
        key: source.get(key, "").strip()
        for key in (
            "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_USER_ID",
            "CLOUDFLARE_API_KEY",
            "CLOUDFLARE_ACCOUNT_ID",
        )
    }
    missing = [key for key, value in values.items() if not value]
    if missing:
        raise ValueError("Missing production secret(s): " + ", ".join(missing))
    if not re.fullmatch(r"[1-9]\d*", values["TELEGRAM_USER_ID"]):
        raise ValueError("TELEGRAM_USER_ID must be your numeric Telegram ID (digits only).")
    if not re.fullmatch(r"[a-fA-F0-9]{32}", values["CLOUDFLARE_ACCOUNT_ID"]):
        raise ValueError(
            "CLOUDFLARE_ACCOUNT_ID must be the 32-character hexadecimal account ID, "
            "not an API token, email address, or dashboard URL."
        )
    image, sha = source.get("IMAGE_REF", ""), source.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[a-f0-9]{40}", sha) or not re.fullmatch(
        rf"ghcr\.io/[a-z0-9._-]+/eattrack:{sha}@sha256:[a-f0-9]{{64}}", image
    ):
        raise ValueError("IMAGE_REF must be a digest-pinned eattrack image matching GITHUB_SHA.")
    values.update(
        {
            "CLOUDFLARE_MODEL": source.get("CLOUDFLARE_MODEL") or "@cf/zai-org/glm-4.7-flash",
            "CLOUDFLARE_TEMPERATURE": "0.2",
            "AI_REQUEST_TIMEOUT_SECONDS": "30",
            "MONGODB_URI": "mongodb://mongodb:27017",
            "MONGODB_DATABASE": source.get("MONGODB_DATABASE") or "eattrack",
            "TIMEZONE": source.get("TIMEZONE") or "Europe/Budapest",
            "NUDGE_TIMES": source.get("NUDGE_TIMES") or "14:00,21:00",
            "LOG_LEVEL": "INFO",
            "APP_IMAGE": image,
            "IMAGE_TAG": sha,
        }
    )
    invalid_lines = [
        key for key, value in values.items() if any(char in value for char in "\n\r\x00")
    ]
    if invalid_lines:
        raise ValueError("These runtime settings must be single-line: " + ", ".join(invalid_lines))
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
    path.chmod(0o600)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("::error::Environment preparation needs exactly one output path.", file=sys.stderr)
        raise SystemExit(1)
    try:
        write_environment(Path(sys.argv[1]), dict(os.environ))
    except ValueError as error:
        # Messages are authored above and contain setting names, never their values.
        print(f"::error::Environment preparation failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    except OSError:
        print("::error::Could not write the protected runtime environment file.", file=sys.stderr)
        raise SystemExit(1) from None
