"""API keys: one from GATEWAY_API_KEY, any number of named ones from API_KEYS_FILE.

The file has a `name:key` per line; blank lines and lines starting with # are skipped. The name is
what metrics and logs show, so it must not be a secret. Only SHA-256 digests stay in memory.
"""

import hashlib
import hmac
import re
from pathlib import Path

DEFAULT = "default"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


def digest(key: str) -> bytes:
    return hashlib.sha256(key.encode()).digest()


def parse(text: str, source: str) -> dict[str, bytes]:
    """Names to digests. Errors give the line number and never the line: it holds a key."""
    found = {}
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, key = (part.strip() for part in line.partition(":"))
        if not separator or not NAME.fullmatch(name):
            raise ValueError(f"{source} line {number}: expected name:key, name in a-z, 0-9 and -")
        if len(key) < 24:
            raise ValueError(f"{source} line {number}: the key must have at least 24 characters")
        if name in found:
            raise ValueError(f"{source} line {number}: {name} is there twice")
        if digest(key) in found.values():
            raise ValueError(f"{source} line {number}: {name} has another client's key")
        found[name] = digest(key)
    if not found:
        raise ValueError(f"{source} holds no keys")
    return found


class Keys:
    def __init__(self, single: str = "", path: str = ""):
        self.digests = parse(Path(path).read_text(), "API_KEYS_FILE") if path else {}
        if single:
            if DEFAULT in self.digests:
                raise ValueError(f"{DEFAULT} in API_KEYS_FILE is the name of GATEWAY_API_KEY")
            self.digests[DEFAULT] = digest(single)

    def client(self, authorization: str | None) -> str | None:
        """The name behind an Authorization header, or None. Compares every key, in fixed time."""
        scheme, _, token = (authorization or "").partition(" ")
        given, name = digest(token.strip()), None
        for candidate, known in self.digests.items():
            if hmac.compare_digest(given, known):
                name = candidate
        return name if scheme.lower() == "bearer" else None
