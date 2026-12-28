"""API keys from the environment and from a file."""

import os
import time

import pytest
from support import KEY, chat, serve

from gateway.keys import Keys, parse

A, B = "a" * 24, "b" * 24
TICK = 0.02  # longer than the steps in which a filesystem counts time


def bearer(key):
    return {"Authorization": f"Bearer {key}"}


def test_a_file_of_named_keys(tmp_path):
    path = tmp_path / "keys"
    path.write_text(f"# clients\nshop: {A}\n\nsearch:{B}\n")
    keys = Keys(KEY, str(path))
    assert [keys.client(f"Bearer {k}") for k in (A, B, KEY)] == ["shop", "search", "default"]
    assert keys.client(f"bearer {A}") == "shop"  # the scheme is case-insensitive (RFC 9110)
    for wrong in (None, "", A, f"Basic {A}", "Bearer", "Bearer ", f"Bearer {A}x", "Bearer é"):
        assert keys.client(wrong) is None
    assert A not in repr(vars(keys))


@pytest.mark.parametrize(
    "text, problem",
    [
        ("", "no keys"),
        (A, "line 1: expected name:key"),
        (f"Shop:{A}", "line 1: expected name:key"),
        (f"shop:{A}\nsearch:short", "line 2: the key must have"),
        (f"shop:{A}\nsearch:{B}\u00e9", "line 2: the key must be printable ASCII"),
        (f"shop:{A}\nsearch:{B}\x00", "line 2: the key must be printable ASCII"),
        (f"shop:{A}\nshop:{B}", "line 2: shop is there twice"),
        (f"shop:{A}\nsearch:{A}", "line 2: search has another"),
    ],
)
def test_a_bad_file_says_which_line_without_showing_it(text, problem):
    with pytest.raises(ValueError, match=problem) as caught:
        parse(text, "file")
    assert A not in str(caught.value) and "short" not in str(caught.value)


def test_a_file_written_on_windows_is_read_like_any_other(tmp_path):
    # PowerShell's Out-File -Encoding utf8 starts a file with a byte order mark, which no editor
    # shows: line 1 was refused as not being name:key, and it was.
    path = tmp_path / "keys"
    for first, clients in ((f"shop:{A}", ["shop", "search"]), ("# clients", [None, "search"])):
        path.write_bytes(b"\xef\xbb\xbf" + f"{first}\r\nsearch:{B}\r\n".encode())
        keys = Keys("", str(path))
        assert [keys.client(f"Bearer {key}") for key in (A, B)] == clients


def test_a_file_that_cannot_be_read_names_the_variable(tmp_path):
    path = tmp_path / "keys"
    path.write_bytes(b"shop:\xff" + A.encode())
    with pytest.raises(ValueError, match="API_KEYS_FILE .*: not UTF-8 text"):
        Keys("", str(path))
    with pytest.raises(ValueError, match="API_KEYS_FILE .*: No such file"):
        Keys("", str(tmp_path / "gone"))


def test_the_gateway_takes_a_file_alone(tmp_path):
    path = tmp_path / "keys"
    path.write_text(f"shop:{A}")
    with serve(api_key="", api_keys_file=str(path)) as c:
        assert chat(c, headers=bearer(A)).status_code == 200
        assert chat(c, headers=bearer(KEY)).status_code == 401


def test_default_may_not_have_two_keys(tmp_path):
    path = tmp_path / "keys"
    path.write_text(f"default:{A}")
    with pytest.raises(ValueError, match="GATEWAY_API_KEY"):
        Keys(KEY, str(path))


def test_the_one_key_may_not_be_a_named_clients_key_as_well(tmp_path):
    # Giving the one key a name in the file, with GATEWAY_API_KEY still set: the client stayed
    # "default" in the log and in its limits, and the name in the file meant nothing.
    path = tmp_path / "keys"
    path.write_text(f"shop:{KEY}\nsearch:{B}")
    with pytest.raises(ValueError, match="GATEWAY_API_KEY is also the key of shop") as caught:
        Keys(KEY, str(path))
    assert KEY not in str(caught.value)
    assert Keys("", str(path)).client(f"Bearer {KEY}") == "shop"


def test_a_rotated_file_takes_effect_without_a_restart(tmp_path):
    clock = iter(range(0, 1000, 10)).__next__
    path = tmp_path / "keys"
    path.write_text(f"shop:{A}")
    seen = []
    keys = Keys(KEY, str(path), clock=clock, on_reload=seen.append)
    assert keys.client(f"Bearer {A}") == "shop" and seen == []

    # As Kubernetes updates a mounted Secret: a new file takes the old one's place.
    (tmp_path / "new").write_text(f"shop:{B}")
    (tmp_path / "new").replace(path)
    assert keys.client(f"Bearer {B}") == "shop"
    assert keys.client(f"Bearer {A}") is None and keys.client(f"Bearer {KEY}") == "default"
    assert seen == ["ok"]


def test_a_broken_update_keeps_the_keys_in_force(tmp_path, caplog):
    clock = iter(range(0, 1000, 10)).__next__
    path = tmp_path / "keys"
    path.write_text(f"shop:{A}")
    seen = []
    keys = Keys("", str(path), clock=clock, on_reload=seen.append)
    path.write_text("shop:too-short")
    assert keys.client(f"Bearer {A}") == "shop"
    assert keys.client(f"Bearer {A}") == "shop" and seen == ["error"]  # reported once
    assert "line 1" in caplog.text and "too-short" not in caplog.text
    path.unlink()
    assert keys.client(f"Bearer {A}") == "shop" and seen == ["error", "error"]


def test_the_file_is_looked_at_no_more_than_once_in_five_seconds(tmp_path):
    now = [0.0]
    path = tmp_path / "keys"
    path.write_text(f"shop:{A}")
    keys = Keys("", str(path), clock=lambda: now[0])
    path.write_text(f"search:{B}")
    now[0] = 4.9
    assert keys.client(f"Bearer {B}") is None
    now[0] = 5.0
    assert keys.client(f"Bearer {B}") == "search"


def test_a_file_that_becomes_readable_is_read_without_another_change(tmp_path):
    # Written for root only, then opened up with chmod: the time of its last write stays, so the
    # gateway took it for the file it had already failed to read, and never looked again.
    clock = iter(range(0, 1000, 10)).__next__
    path = tmp_path / "keys"
    path.write_text(f"shop:{A}")
    keys = Keys("", str(path), clock=clock)
    path.write_text(f"search:{B}")
    path.chmod(0)
    keys.client(None)
    time.sleep(TICK)
    path.chmod(0o600)
    assert keys.client(f"Bearer {B}") == "search" and keys.client(f"Bearer {A}") is None


def test_a_file_changed_with_its_old_time_and_size_is_read_again(tmp_path):
    clock = iter(range(0, 1000, 10)).__next__
    path = tmp_path / "keys"
    path.write_text(f"shop:{A}")
    before = path.stat()
    keys = Keys("", str(path), clock=clock)
    time.sleep(TICK)
    path.write_text(f"shop:{B}")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # as cp -p and rsync -t do
    assert keys.client(f"Bearer {B}") == "shop" and keys.client(f"Bearer {A}") is None
