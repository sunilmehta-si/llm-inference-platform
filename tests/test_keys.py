"""API keys from the environment and from a file."""

import pytest
from support import KEY, chat, serve

from gateway.keys import Keys, parse

A, B = "a" * 24, "b" * 24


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
        (f"shop:{A}\nshop:{B}", "line 2: shop is there twice"),
        (f"shop:{A}\nsearch:{A}", "line 2: search has another"),
    ],
)
def test_a_bad_file_says_which_line_without_showing_it(text, problem):
    with pytest.raises(ValueError, match=problem) as caught:
        parse(text, "file")
    assert A not in str(caught.value) and "short" not in str(caught.value)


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
