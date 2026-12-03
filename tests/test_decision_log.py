import json
import threading
from datetime import datetime as real_datetime
from pathlib import Path

import scene_switch.decision_log as dlog_mod
from scene_switch.decision_log import (
    DecisionLog,
    format_entry,
    format_recent,
    format_stats,
)


def test_disabled_zero_write(tmp_path: Path):
    directory = tmp_path / "decision_log"
    log = DecisionLog()
    log.configure(directory, enabled=False, days=7)
    log.append("route", scene="code", applied=True, source="force")
    log.sweep()
    assert not directory.exists()
    assert log.snapshot()["enabled"] is False
    assert log.tail(10) == []


def test_append_tail_and_aggregates(tmp_path: Path):
    directory = tmp_path / "decision_log"
    log = DecisionLog()
    log.configure(directory, enabled=True, days=7)
    log.append(
        "route",
        umo="g:a",
        sender="u1",
        scene="code",
        provider="p1",
        source="judge",
        reason="r",
        effort="high",
        applied=True,
        changed=True,
    )
    log.append(
        "route",
        umo="g:a",
        sender="u2",
        scene="chat",
        provider="p2",
        source="sticky",
        applied=True,
        changed=False,
    )
    log.append(
        "route",
        umo="g:a",
        sender="u3",
        scene="code",
        provider="p1",
        source="consent",
        applied=False,
    )
    log.append("judge", action="route", scene="code", latency_ms=1500, timed_out=False)
    log.append("blocked", blocked="silence")

    files = list(directory.glob("decisions-*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 5
    entries = [json.loads(line) for line in lines]
    assert entries[0]["kind"] == "route"
    assert "preview" not in entries[0]

    snap = log.snapshot()
    assert snap["scene_total"] == {"code": 1, "chat": 1}
    assert snap["scene_today"] == {"code": 1, "chat": 1}
    assert snap["source_total"] == {"judge": 1, "sticky": 1, "consent": 1}
    assert snap["judge_count"] == 1
    assert snap["judge_avg_ms"] == 1500
    assert snap["judge_max_ms"] == 1500
    assert snap["blocked_total"] == {"silence": 1}

    tail = log.tail(3)
    assert [entry["kind"] for entry in tail] == ["blocked", "judge", "route"]
    assert tail[-1]["scene"] == "code"


def test_daily_rotation(tmp_path: Path, monkeypatch):
    holder = {"now": real_datetime(2026, 9, 2, 23, 59, 0)}

    class FakeDatetime(real_datetime):
        @classmethod
        def now(cls):  # noqa: N802 - mirrors datetime API
            return holder["now"]

    monkeypatch.setattr(dlog_mod, "datetime", FakeDatetime)
    log = DecisionLog()
    log.configure(tmp_path / "decision_log", enabled=True, days=7)
    log.append("route", scene="chat", applied=True, source="force")
    holder["now"] = real_datetime(2026, 9, 3, 0, 0, 30)
    log.append("route", scene="code", applied=True, source="force")

    names = sorted(
        path.name for path in (tmp_path / "decision_log").glob("decisions-*.jsonl")
    )
    assert names == ["decisions-20260902.jsonl", "decisions-20260903.jsonl"]
    snap = log.snapshot()
    assert snap["scene_total"] == {"chat": 1, "code": 1}
    assert snap["scene_today"] == {"code": 1}


def test_sweep_removes_expired_files(tmp_path: Path):
    directory = tmp_path / "decision_log"
    log = DecisionLog()
    log.configure(directory, enabled=True, days=7)
    stale = directory / "decisions-20200101.jsonl"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.write_text(
        '{"ts":"2020-01-01T00:00:00","kind":"route"}\n', encoding="utf-8"
    )
    log.append("route", scene="chat", applied=True, source="force")
    assert not stale.exists()
    files = list(directory.glob("decisions-*.jsonl"))
    assert len(files) == 1
    assert files[0].name != "decisions-20200101.jsonl"


def test_concurrent_appends_keep_all_lines(tmp_path: Path):
    log = DecisionLog()
    log.configure(tmp_path / "decision_log", enabled=True, days=7)
    barrier = threading.Barrier(8)
    errors: list[BaseException] = []

    def writer(index: int) -> None:
        try:
            barrier.wait()
            for step in range(25):
                log.append(
                    "route",
                    scene="chat",
                    applied=True,
                    source=f"s{index}",
                    sender=f"u{step}",
                )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    files = list((tmp_path / "decision_log").glob("decisions-*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 200


def test_format_helpers():
    assert "未开启" in format_stats({"enabled": False})
    line = format_entry(
        {
            "ts": "2026-09-03T14:22:31",
            "kind": "route",
            "scene": "code",
            "source": "judge",
            "effort": "high",
            "applied": False,
        }
    )
    assert line.startswith("09-03 14:22:31")
    assert "思考=high" in line
    assert "未生效" in line
    assert format_recent([]) == "决策日志暂无记录。"

    text = format_stats(
        {
            "enabled": True,
            "scene_total": {"code": 3},
            "scene_today": {"code": 1},
            "source_total": {"judge": 2},
            "judge_count": 2,
            "judge_avg_ms": 1200,
            "judge_max_ms": 1500,
            "blocked_total": {"silence": 1},
        }
    )
    assert "场景（今日/累计）：code 1/3" in text
    assert "判定来源：judge=2" in text
    assert "审判：2 次，平均 1.2s，最长 1.5s" in text
    assert "拦截：silence=1" in text

def test_tail_skips_corrupt_records_and_handles_chunk_boundaries(tmp_path, monkeypatch):
    monkeypatch.setattr(dlog_mod, "_TAIL_CHUNK_BYTES", 17)
    log = DecisionLog()
    log.configure(tmp_path, enabled=True)
    earlier = {"kind": "route", "scene": "早"}
    latest = {"kind": "route", "scene": "最近", "preview": "跨块" * 100}
    encode = lambda entry: json.dumps(entry, ensure_ascii=False).encode("utf-8")
    (tmp_path / "decisions-20260902.jsonl").write_bytes(encode(earlier) + b"\n")
    (tmp_path / "decisions-20260903.jsonl").write_bytes(
        b"\n".join([encode(latest), b'"\xff"', b"[]", b"null", b'{"kind":42}', b'{"kind":'])
    )

    assert log.tail(2) == [latest, earlier]
    assert log.tail(2, max_files=1) == [latest]
    assert "最近" in format_recent(log.tail(2))


def test_stats_roll_over_before_the_next_event(tmp_path, monkeypatch):
    class FakeDatetime(real_datetime):
        value = real_datetime(2026, 9, 2, 23, 59)

        @classmethod
        def now(cls):
            return cls.value

    monkeypatch.setattr(dlog_mod, "datetime", FakeDatetime)
    log = DecisionLog()
    log.configure(tmp_path, enabled=True)
    log.append("route", scene="chat", applied=True)

    FakeDatetime.value = real_datetime(2026, 9, 3)

    snapshot = log.snapshot()
    assert snapshot["date"] == "20260903"
    assert snapshot["scene_today"] == {}
    assert snapshot["scene_total"] == {"chat": 1}


def test_retention_includes_today_and_reacts_to_config_changes(tmp_path, monkeypatch):
    class FakeDatetime(real_datetime):
        @classmethod
        def now(cls):
            return real_datetime(2026, 9, 3, 8)

    monkeypatch.setattr(dlog_mod, "datetime", FakeDatetime)
    today = tmp_path / "decisions-20260903.jsonl"
    yesterday = tmp_path / "decisions-20260902.jsonl"
    other = tmp_path / "decisions-2026.jsonl"
    for path in (today, yesterday, other):
        path.touch()

    log = DecisionLog()
    log.configure(tmp_path, enabled=True, days=2)
    log.sweep()
    assert yesterday.exists()

    log.configure(tmp_path, enabled=True, days=1)
    log.sweep()
    assert today.exists()
    assert not yesterday.exists()
    assert other.exists()


def test_nonfinite_latency_does_not_break_logging_or_display(tmp_path):
    log = DecisionLog()
    log.configure(tmp_path, enabled=True)
    log.append("judge", latency_ms=float("inf"), action="skip")

    assert "latency_ms" not in log.tail(1)[0]
    assert "审判" in format_entry({"kind": "judge", "latency_ms": float("nan")})
