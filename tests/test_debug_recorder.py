from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path

import numpy as np

from onmyoji.debug_recorder import DebugFlightRecorder
from onmyoji.logger import get_logger
from onmyoji.tasks import ExplorationStats, StopReason
from onmyoji.tui.runner import (
    ExecutionController,
    QueuedTask,
    QueueExecutor,
    TaskType,
    build_default_exploration_config,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point


def _solid_frame(val: int) -> np.ndarray:
    return np.full((64, 96, 3), val, dtype=np.uint8)


def test_recorder_ring_buffer_dump_and_pruning(tmp_path: Path) -> None:
    now = [100.0]
    wall_base = datetime(2026, 12, 23, 12, 0, 0)

    recorder = DebugFlightRecorder(
        base_dir=tmp_path / "incidents",
        max_frames=3,
        min_frame_interval=1.5,
        max_incidents=2,
        trigger_cooldown=0.0,
        time_fn=lambda: now[0],
        wall_time_fn=lambda: wall_base + timedelta(seconds=now[0] - 100.0),
    )
    recorder.attach_logger()
    try:
        # 同场景间隔 < 1.5s 不重复占满历史槽位，但场景切换立刻入队
        recorder.record_frame("COURTYARD", _solid_frame(10))
        now[0] += 0.3
        recorder.record_frame("COURTYARD", _solid_frame(20))
        now[0] += 0.5
        recorder.record_frame("EXPLORATION_MAP", _solid_frame(30))
        now[0] += 2.0
        recorder.record_frame("EXPLORATION_MAP", _solid_frame(40))
        recorder.record_event("click", "(800, 450)", x=800, y=450)
        get_logger("onmyoji.test_debug").warning("测试现场日志")

        d1 = recorder.dump_incident("exception", detail="boom", force=True)
        assert d1 is not None and d1.is_dir()

        summary = json.loads((d1 / "summary.json").read_text(encoding="utf-8"))
        assert summary["trigger"] == "exception"
        assert summary["detail"] == "boom"
        assert summary["last_scene"] == "EXPLORATION_MAP"
        assert any(e["kind"] == "click" and e["x"] == 800 for e in summary["recent_events"])
        assert any(e["kind"] == "scene" and "EXPLORATION_MAP" in e["detail"] for e in summary["recent_events"])
        # 3 帧历史 JPG + 1 帧无损最新 PNG
        jpgs = list((d1 / "frames").glob("*.jpg"))
        pngs = list((d1 / "frames").glob("*.png"))
        assert len(jpgs) == 3
        assert len(pngs) == 1
        assert "测试现场日志" in (d1 / "recent_logs.txt").read_text(encoding="utf-8")

        # 验证最大保留数量自动清理（max_incidents=2）
        now[0] += 5.0
        d2 = recorder.dump_incident("stuck_unknown", detail="u1")
        now[0] += 5.0
        d3 = recorder.dump_incident("stuck_stall", detail="s1")
        assert d2 is not None and d3 is not None
        remaining = sorted(p.name for p in (tmp_path / "incidents").iterdir() if p.is_dir())
        assert len(remaining) == 2
        assert d1.name not in remaining
    finally:
        recorder.detach_logger()


def test_recorder_detects_unknown_and_stall_and_respects_pause(tmp_path: Path) -> None:
    now = [0.0]
    recorder = DebugFlightRecorder(
        base_dir=tmp_path / "incidents",
        unknown_stuck_seconds=10.0,
        same_scene_stuck_seconds=20.0,
        trigger_cooldown=60.0,
        time_fn=lambda: now[0],
    )
    recorder.record_frame("UNKNOWN", _solid_frame(1))

    # 暂停/休息期间不应误报
    recorder.set_paused_tracking(True)
    now[0] = 30.0
    assert recorder.check_stuck() is None
    recorder.set_paused_tracking(False)

    # 恢复后重新计时：5s 不触发，12s 触发 stuck_unknown
    now[0] = 35.0
    assert recorder.check_stuck() is None
    now[0] = 42.0
    d_unknown = recorder.check_stuck()
    assert d_unknown is not None and "stuck_unknown" in d_unknown.name

    # 切换到非战斗场景，无进展超过 20s 触发 stuck_stall
    now[0] = 50.0
    recorder.record_frame("EXPLORATION_STAGE", _solid_frame(2))
    now[0] = 75.0
    d_stall = recorder.check_stuck()
    assert d_stall is not None and "stuck_stall" in d_stall.name


def test_queue_executor_dumps_incident_on_exception_and_abnormal_stop(tmp_path: Path) -> None:
    class _FakeController:
        def click(self, pt, size=None):
            return pt

    class _FakeBot:
        def __init__(self) -> None:
            self.controller = _FakeController()
            self.scene = Scene.EXPLORATION_MAP

        def detect_current_scene(self):
            return self.scene, _solid_frame(88)

        def navigate_to(self, target: Scene) -> None:
            self.scene = target

    class _AbnormalExplore:
        def __init__(self, bot, cfg, sleep_fn=None) -> None:
            self._bot = bot

        def run(self) -> ExplorationStats:
            self._bot.detect_current_scene()
            self._bot.controller.click(Point(500, 300))
            return ExplorationStats(
                stopped_scene=Scene.EXPLORATION_MAP,
                stop_reason=StopReason.FAILED_TO_ENTER_CHAPTER,
            )

    recorder = DebugFlightRecorder(base_dir=tmp_path / "incidents")
    executor = QueueExecutor(
        lambda: _FakeBot(),  # type: ignore[arg-type]
        ExecutionController(),
        explore_runner_factory=_AbnormalExplore,
        debug_recorder=recorder,
    )
    executor.run_queue(
        [
            QueuedTask(
                task_type=TaskType.EXPLORATION,
                config=build_default_exploration_config(max_chapters=1),
            )
        ]
    )

    dirs = [p for p in (tmp_path / "incidents").iterdir() if p.is_dir()]
    assert len(dirs) == 1
    assert "abnormal_failed_to_enter_chapter" in dirs[0].name
    summary = json.loads((dirs[0] / "summary.json").read_text(encoding="utf-8"))
    assert any(e["kind"] == "click" and e["x"] == 500 and e["y"] == 300 for e in summary["recent_events"])
    assert len(list((dirs[0] / "frames").glob("*.png"))) == 1
