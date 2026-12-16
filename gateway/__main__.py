"""python -m gateway          serve
python -m gateway check    read the settings, print them without their secrets, and stop
"""

import os
import sys
from dataclasses import fields

import uvicorn

from gateway.app import create_app
from gateway.config import Settings
from gateway.keys import Keys


def check(settings: Settings) -> list[str]:
    clients = sorted(Keys(settings.api_key, settings.api_keys_file).digests)
    lines = [f"clients: {', '.join(clients)}"]
    for item in fields(settings):
        value = getattr(settings, item.name)
        if item.metadata.get("secret"):
            value = "(set)" if value else "(not set)"
        lines.append(f"{item.metadata['env']}={value}")
    return lines


def main(arguments: list[str]) -> int:
    if arguments not in ([], ["check"]):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        settings = Settings.from_env()
        lines = check(settings)
        app = create_app(settings)
    except (OSError, ValueError) as error:
        print(f"gateway: {error}", file=sys.stderr)
        return 1
    if arguments:
        print("\n".join(lines))
        return 0
    uvicorn.run(
        app,
        host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
        port=int(os.environ.get("GATEWAY_PORT", "8000")),
        # One process: admission and rates are counted in it.
        workers=1,
        # On SIGTERM take no new request and let the running ones end, at their own deadline.
        timeout_graceful_shutdown=int(settings.request_timeout) + 1,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
