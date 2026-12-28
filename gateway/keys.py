"""API keys: one from GATEWAY_API_KEY, any number of named ones from API_KEYS_FILE.

The file has a `name:key` per line; blank lines and lines starting with # are skipped. The name is
what metrics and logs show, so it must not be a secret. Only SHA-256 digests stay in memory.
"""

import hashlib
import hmac
import logging
import os
import re
import time
from pathlib import Path

from gateway.config import sendable

logger = logging.getLogger("gateway")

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
        if not sendable(key):
            # No client could send it in an Authorization header, so it would never match.
            raise ValueError(f"{source} line {number}: the key must be printable ASCII")
        if name in found:
            raise ValueError(f"{source} line {number}: {name} is there twice")
        if digest(key) in found.values():
            raise ValueError(f"{source} line {number}: {name} has another client's key")
        found[name] = digest(key)
    if not found:
        raise ValueError(f"{source} holds no keys")
    return found


class Keys:
    LOOK_EVERY = 5  # seconds between looks at the file, so a flood of requests is not one of stats

    def __init__(self, single="", path="", clock=time.monotonic, on_reload=lambda outcome: None):
        self.single, self.path = single, path
        self.clock, self.on_reload = clock, on_reload
        self.looked, self.seen = clock(), self.signature()
        self.digests = self.load()

    def read(self) -> str:
        """The file's text. An error names the variable, as every other bad setting does."""
        try:
            # utf-8-sig: without the byte order mark that Windows tools put in front, which
            # would be part of the first line's name, or hide that it is a comment.
            return Path(self.path).read_text(encoding="utf-8-sig")
        except OSError as error:
            raise ValueError(f"API_KEYS_FILE {self.path}: {error.strerror or error}") from None
        except UnicodeDecodeError:
            raise ValueError(f"API_KEYS_FILE {self.path}: not UTF-8 text") from None

    def load(self) -> dict[str, bytes]:
        found = parse(self.read(), "API_KEYS_FILE") if self.path else {}
        if self.single:
            if DEFAULT in found:
                raise ValueError(f"{DEFAULT} in API_KEYS_FILE is the name of GATEWAY_API_KEY")
            for name, known in found.items():
                if known == digest(self.single):
                    # One key, two names: the client would be "default", whatever the file says.
                    raise ValueError(f"GATEWAY_API_KEY is also the key of {name} in API_KEYS_FILE")
            found[DEFAULT] = digest(self.single)
        return found

    def signature(self):
        """Changes whenever the file does, also when another file takes its place.

        ctime moves with its mode as well, which may be all that kept it from being read, and unlike
        mtime it is never set back, as cp -p and rsync -t do.
        """
        try:
            stat = os.stat(self.path) if self.path else None
        except OSError:
            return "missing"
        return stat and (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)

    def refresh(self):
        """Read a changed file. One that cannot be used leaves the keys in force as they were."""
        if not self.path or self.clock() - self.looked < self.LOOK_EVERY:
            return
        self.looked = self.clock()
        current = self.signature()
        if current == self.seen:
            return
        self.seen = current
        try:
            self.digests = self.load()
        except (OSError, ValueError) as error:
            logger.error("API keys not reloaded, the earlier ones stay in force: %s", error)
            self.on_reload("error")
        else:
            logger.info("API keys reloaded: %d clients", len(self.digests))
            self.on_reload("ok")

    def client(self, authorization: str | None) -> str | None:
        """The name behind an Authorization header, or None. Compares every key, in fixed time."""
        self.refresh()
        scheme, _, token = (authorization or "").partition(" ")
        given, name = digest(token.strip()), None
        for candidate, known in self.digests.items():
            if hmac.compare_digest(given, known):
                name = candidate
        return name if scheme.lower() == "bearer" else None
