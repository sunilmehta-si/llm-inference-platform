import os
import secrets
from pathlib import Path

PLACEHOLDER = "replace-with-a-generated-secret-at-least-24-characters"
path = Path(".env")
if path.exists():
    raise SystemExit(".env already exists; left unchanged")
example = Path(".env.example").read_text()
if PLACEHOLDER not in example:
    raise SystemExit(".env.example has no key placeholder; .env not created")
text = example.replace(PLACEHOLDER, secrets.token_urlsafe(32))
# Created exclusively and private from its first byte; never display the generated credential.
descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(descriptor, "w") as file:
    file.write(text)
print("Created private .env. Load it locally with: set -a; source .env; set +a")
