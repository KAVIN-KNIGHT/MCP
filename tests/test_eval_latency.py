"""The benchmark's arithmetic, and one very short run through the real proxy in its own process."""
import ast

import pytest

from plumbline.evalkit import latency
from plumbline.evalkit.proxy_process import peak_memory


def test_added_time_is_paired_call_by_call():
    times = {"direct": [[1.0, 2.0], [3.0, 4.0]], "proxied": [[1.5, 3.0], [3.5, 5.0]]}
    result = latency.added(times)
    assert result["n"] == 4 and result["mean"] == pytest.approx(0.75) and result["median"] == pytest.approx(0.75) and result["max"] == 1.0
    assert result["mean_ci95"] == [0.75, 0.75]          # both blocks have the same mean
    with pytest.raises(ValueError):
        latency.added({"direct": [[1.0]], "proxied": [[1.0, 2.0]]})


def test_made_up_servers_are_valid_code_and_lose_one_check():
    before, after = latency.made_up_server(45), latency.made_up_server(45, changed=True)
    assert len(before) == 4 and all(ast.parse(text) for text in (*before.values(), *after.values()))
    assert [name for name in before if before[name] != after[name]] == ["shared.py"]


def test_a_short_run(tmp_path):
    result = latency.run(calls=40, block=20, warm_up=10, sizes={"small": 5}, repeats=1, out=tmp_path / "latency.json")
    assert result["calls_per_arm"] == 40 and result["milliseconds_per_call"]["through_plumbline"]["n"] == 40
    process = result["proxy_process"]
    assert process["ended_normally"] and process["events_written"] >= 50
    if peak_memory() is not None:
        assert process["peak_memory_mb"] >= process["memory_before_the_first_call_mb"] > 5
    assert result["scan_and_comparison"]["small"]["tools_found"] == 5
    assert "not security cases" in result["kind_of_test"] and "SQLite" in result["store"]
