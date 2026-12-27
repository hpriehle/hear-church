"""scripts/bench_cpu_lag.py: the per-minute table and its verdict (the run itself needs 10 minutes of audio)."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("bench_cpu_lag", Path(__file__).parents[1] / "scripts/bench_cpu_lag.py")
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


def test_minutes_count_lines_skips_and_seconds_behind():
    lines = [{"at": 5, "lag": 2.0, "heard": 6.0}, {"at": 30, "lag": 4.0, "heard": None},   # its voice was dropped
             {"at": 50, "lag": None},                                                      # skipped to catch up
             {"at": 70, "lag": 9.0, "heard": 12.0},
             {"at": 185, "lag": 3.0, "heard": 7.0}]                                        # after the end: last minute
    rows = bench.minute_rows(lines, 3)
    assert rows[0] == {"minute": 1, "lines": 3, "skipped": 1, "median": 3.0, "max": 4.0,
                       "heard": 1, "heard_median": 6.0, "heard_max": 6.0}
    assert (rows[1]["max"], rows[1]["heard_max"]) == (9.0, 12.0)
    assert (rows[2]["lines"], rows[2]["max"], rows[2]["heard_max"]) == (1, 3.0, 7.0)
    assert "12.0 s" in bench.verdict(rows, 10, "heard_max")   # judged on when lines are heard


def test_verdict_tells_bounded_from_growing():
    def rows(*worst):
        return [{"max": w} for w in worst]

    assert bench.verdict(rows(3, 5, 4, 6), 10).startswith("BOUNDED")
    assert bench.verdict(rows(5, 9, 20, 40), 10).startswith("GROWS")
    assert bench.verdict(rows(16, 5, 4, 6), 10).startswith("ABOVE LIMIT")   # a slow start that recovered
    assert bench.verdict(rows(None, None), 10) == "NO SPEECH RECOGNISED"


def test_voices_get_one_thread_where_recognition_runs_on_the_cpu(monkeypatch):
    """Intel Macs: a pool of threads per voice took the cores from speech recognition (docs/intel-lag.md)."""
    import sys
    import types

    from app import stt
    from app.tts import engines

    made = []

    class Opts:
        intra_op_num_threads = inter_op_num_threads = 0

    fake = types.SimpleNamespace(SessionOptions=Opts,
                                 InferenceSession=lambda path, sess_options, providers: made.append(sess_options) or "new")
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)
    monkeypatch.setattr(stt, "_cuda_usable", lambda: False)
    voice = types.SimpleNamespace(session="default")

    monkeypatch.setattr(stt, "resolve_engine", lambda engine: "mlx")            # Apple Silicon: untouched
    engines._share_cpu(voice, "v.onnx")
    assert voice.session == "default" and not made

    monkeypatch.setattr(stt, "resolve_engine", lambda engine: "faster-whisper")  # Intel Mac, Windows PC
    engines._share_cpu(voice, "v.onnx")
    assert voice.session == "new" and made[0].intra_op_num_threads == 1

    voice.session = "default"
    monkeypatch.setattr(stt, "_cuda_usable", lambda: True)                       # recognition on an NVIDIA GPU
    engines._share_cpu(voice, "v.onnx")
    assert voice.session == "default"
