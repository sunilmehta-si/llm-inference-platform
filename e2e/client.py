"""Runs in a pod of its own, as a client in the cluster would. Standard library only.

python client.py ask KEY             the status of one request
python client.py stream KEY WORDS    stream an answer of WORDS words, print what arrived
python client.py reach URL           the status of a GET, or "unreachable"
"""

import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

GATEWAY = "http://inference-gateway:8000"


def chat(key: str, words: int, stream: bool):
    body = {
        "model": "stub",
        "messages": [{"role": "user", "content": " ".join(["word"] * words)}],
        "max_tokens": 400,
        "stream": stream,
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    url = f"{GATEWAY}/v1/chat/completions"
    return urlopen(Request(url, json.dumps(body).encode(), headers), timeout=100)


def status(ask) -> str:
    try:
        with ask() as response:
            return str(response.status)
    except HTTPError as error:
        return str(error.code)
    except (URLError, TimeoutError):
        return "unreachable"


def stream(key: str, words: int):
    text, done = "", False
    with chat(key, words, True) as response:
        for line in response:
            if line.startswith(b"data: [DONE]"):
                done = True
            elif line.startswith(b"data: "):
                event = json.loads(line[6:])
                text += "".join(c["delta"].get("content") or "" for c in event["choices"])
                print("started" if len(text.split()) == 1 else "", end="", flush=True)
    print(f"\nwords={text.count('word')} done={done}")


if __name__ == "__main__":
    command, *rest = sys.argv[1:]
    if command == "ask":
        print(status(lambda: chat(rest[0], 1, False)))
    elif command == "stream":
        stream(rest[0], int(rest[1]))
    elif command == "reach":
        print(status(lambda: urlopen(rest[0], timeout=4)))
    else:
        sys.exit(__doc__)
