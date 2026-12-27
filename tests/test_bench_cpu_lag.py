"""scripts/bench_cpu_lag.py: the per-minute table and its verdict (the run itself needs 10 minutes of audio)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("bench_cpu_lag", Path(__file__).parents[1] / "scripts/bench_cpu_lag.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def test_minutes_count_lines_skips_and_seconds_behind():
    lines = [{"at": 5, "lag": 2.0}, {"at": 30, "lag": 4.0}, {"at": 50, "lag": None},   # minute 1: one skipped
             {"at": 70, "lag": 9.0},
             {"at": 185, "lag": 3.0}]                                                 # after the end: last minute
    rows = bench.minute_rows(lines, 3)
    assert rows[0] == {"minute": 1, "lines": 3, "skipped": 1, "median": 3.0, "max": 4.0}
    assert rows[1]["max"] == 9.0
    assert rows[2] == {"minute": 3, "lines": 1, "skipped": 0, "median": 3.0, "max": 3.0}


def test_verdict_tells_bounded_from_growing():
    def rows(*worst):
        return [{"max": w} for w in worst]

    assert bench.verdict(rows(3, 5, 4, 6), 10).startswith("BOUNDED")
    assert bench.verdict(rows(5, 9, 20, 40), 10).startswith("GROWS")
    assert bench.verdict(rows(16, 5, 4, 6), 10).startswith("ABOVE LIMIT")   # a slow start that recovered
    assert bench.verdict(rows(None, None), 10) == "NO SPEECH RECOGNISED"
