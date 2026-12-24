import os

import pytest

from why_fan_loud.docker import parse_size, parse_system_df
from why_fan_loud.text import clean, human_bytes, human_duration, shorten_path, tilde, untouched


@pytest.mark.parametrize(
    ("count", "text"),
    [
        (0, "0 B"),
        (900, "900 B"),
        (1536, "1.5 KB"),
        (250 * 1024**2, "250 MB"),
        (1023.9 * 1024**2, "1.0 GB"),
        (1.4 * 1024**3, "1.4 GB"),
        (2 * 1024**4, "2.0 TB"),
        (-5, "0 B"),
    ],
)
def test_human_bytes(count, text):
    assert human_bytes(count) == text


def test_durations():
    assert [human_duration(s) for s in (5, 720, 7200, 2 * 86400)] == ["5s", "12m", "2h", "2d"]
    assert untouched(3600) == "touched today"
    assert untouched(86400) == "untouched 1 day"
    assert untouched(47 * 86400) == "untouched 47 days"


def test_paths():
    home = os.path.expanduser("~")
    assert tilde(home) == "~"
    assert tilde(f"{home}/code") == "~/code"
    assert tilde(f"{home}-backup/code") == f"{home}-backup/code"
    assert shorten_path("~/code/work/shop", 40) == "~/code/work/shop"
    assert shorten_path("~/code/work/shop", 12) == "…/work/shop"
    assert clean("a\x1b[31mb\udc80") == "a\N{REPLACEMENT CHARACTER}[31mb\N{REPLACEMENT CHARACTER}"


DF = """\
{"Active":"1","Reclaimable":"2.147GB (81%)","Size":"2.6GB","TotalCount":"9","Type":"Images"}
{"Active":"0","Reclaimable":"0B","Size":"0B","TotalCount":"0","Type":"Containers"}
{"Active":"1","Reclaimable":"512MB (50%)","Size":"1GB","TotalCount":"3","Type":"Local Volumes"}
{"Active":"0","Reclaimable":"100MB","Size":"100MB","TotalCount":"4","Type":"Build Cache"}
"""


def test_docker_volumes_are_reported_but_not_promised():
    usage = parse_system_df(DF)
    assert usage.reclaimable == 2_247_000_000
    assert usage.volumes == 512_000_000
    assert "may hold databases" in usage.summary()


def test_docker_parser_survives_nonsense():
    assert parse_size("N/A") == 0
    assert parse_system_df("not json\n{}\n").summary() == "Docker: nothing to reclaim"
