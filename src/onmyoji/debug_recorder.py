"""静默调试黑匣子（Flight Recorder）：运行期仅在内存中维护环形缓冲，异常/卡死/异常停止时自动落盘现场。

设计原则：
- 对用户完全无感：不改 TUI、不弹窗、不刷 INFO 日志，且任何内部错误均静默吞掉，绝不影响主流程；
- 正常运行时零磁盘 I/O：仅在内存保留最近若干帧截图、点击/导航/场景事件时间线与最近日志；
- 磁盘严格有界：默认仅保留最近 20 份现场目录于 `logs/incidents/`（已被 `.gitignore` 忽略），自动清理旧记录。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import json
import logging
from pathlib import Path
import re
import shutil
import threading
import time
from typing import Any, Callable, Optional, Union

import cv2
import numpy as np

from onmyoji.logger import (
    DEFAULT_DATE_FORMAT,
    DEFAULT_FORMAT,
    DEFAULT_LOG_DIR,
    ROOT_LOGGER_NAME,
    get_logger,
)

logger = get_logger(__name__)

DEFAULT_INCIDENT_DIR = DEFAULT_LOG_DIR / "incidents"

ABNORMAL_STOP_REASONS: frozenset[str] = frozenset(
    {
        "failed_to_enter_chapter",
        "failed_to_enter_detail",
        "failed_to_open_preset",
        "stage_not_found",
        "group_not_found",
        "team_not_found",
        "unsupported_scene",
        "preset_incomplete",
    }
)


@dataclass
class _BufferedFrame:
    wall_time: datetime
    mono_time: float
    scene_name: str
    image: np.ndarray


class _RingLogHandler(logging.Handler):
    """内存中保留最近 N 条 onmyoji 日志的轻量级 Handler。"""

    def __init__(self, maxlen: int = 150) -> None:
        super().__init__(level=logging.DEBUG)
        self._lines: deque[str] = deque(maxlen=max(10, maxlen))
        self._lock = threading.Lock()
        self.setFormatter(
            logging.Formatter(fmt=DEFAULT_FORMAT, datefmt=DEFAULT_DATE_FORMAT)
        )

    def emit(self, record: logging.LogRecord) -> None:
        try:
            formatted = self.format(record)
            with self._lock:
                self._lines.append(formatted)
        except Exception:
            pass

    def snapshot_lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def clear(self) -> None:
        with self._lock:
            self._lines.clear()


def _sanitize_slug(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", text.strip()).strip("_")
    return cleaned[:40] or "incident"


def _write_image_unicode(path: Path, image: np.ndarray, params: Optional[list[int]] = None) -> bool:
    """兼容 Windows 中文路径的图片写入函数。"""
    ext = path.suffix or ".png"
    ok, encoded = cv2.imencode(ext, image, params or [])
    if not ok:
        return False
    path.write_bytes(encoded.tobytes())
    return True


class DebugFlightRecorder:
    """后台静默飞行记录器：在卡住、报错或异常停止时自动保留截图、操作轨迹与上下文。"""

    def __init__(
        self,
        base_dir: Optional[Union[str, Path]] = DEFAULT_INCIDENT_DIR,
        *,
        max_frames: int = 8,
        min_frame_interval: float = 1.5,
        max_events: int = 100,
        max_logs: int = 150,
        max_incidents: int = 20,
        unknown_stuck_seconds: float = 25.0,
        same_scene_stuck_seconds: float = 90.0,
        manual_stop_min_runtime: float = 5.0,
        trigger_cooldown: float = 60.0,
        time_fn: Callable[[], float] = time.monotonic,
        wall_time_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.base_dir: Optional[Path] = Path(base_dir) if base_dir is not None else None
        self._max_frames = max(1, int(max_frames))
        self._min_frame_interval = max(0.0, float(min_frame_interval))
        self._max_incidents = max(1, int(max_incidents))
        self._unknown_stuck_seconds = max(1.0, float(unknown_stuck_seconds))
        self._same_scene_stuck_seconds = max(5.0, float(same_scene_stuck_seconds))
        self._manual_stop_min_runtime = max(0.0, float(manual_stop_min_runtime))
        self._trigger_cooldown = max(0.0, float(trigger_cooldown))
        self._now = time_fn
        self._wall_now = wall_time_fn

        self._lock = threading.Lock()
        self._frames: deque[_BufferedFrame] = deque(maxlen=self._max_frames)
        self._latest_frame: Optional[_BufferedFrame] = None
        self._events: deque[dict[str, Any]] = deque(maxlen=max(10, int(max_events)))
        self._log_handler = _RingLogHandler(maxlen=max_logs)
        self._attached_logger: Optional[logging.Logger] = None

        self._started_mono: float = self._now()
        self._last_scene: str = "UNKNOWN"
        self._scene_since: float = self._started_mono
        self._last_progress_mono: float = self._started_mono
        self._last_battles: int = 0
        self._last_stamina: int = 0
        self._last_buffered_scene: Optional[str] = None
        self._last_buffered_mono: float = -1e9
        self._tracking_paused: bool = False
        self._last_dump_by_trigger: dict[str, float] = {}
        self._last_any_dump_mono: float = -1e9

    @property
    def enabled(self) -> bool:
        return self.base_dir is not None

    def attach_logger(self, logger_name: str = ROOT_LOGGER_NAME) -> None:
        if not self.enabled:
            return
        try:
            target = logging.getLogger(logger_name)
            if self._attached_logger is not None:
                self.detach_logger()
            target.addHandler(self._log_handler)
            self._attached_logger = target
        except Exception:
            pass

    def detach_logger(self) -> None:
        try:
            if self._attached_logger is not None:
                self._attached_logger.removeHandler(self._log_handler)
                self._attached_logger = None
        except Exception:
            pass

    def reset(self) -> None:
        now = self._now()
        with self._lock:
            self._frames.clear()
            self._latest_frame = None
            self._events.clear()
            self._log_handler.clear()
            self._started_mono = now
            self._last_scene = "UNKNOWN"
            self._scene_since = now
            self._last_progress_mono = now
            self._last_battles = 0
            self._last_stamina = 0
            self._last_buffered_scene = None
            self._last_buffered_mono = -1e9
            self._tracking_paused = False
            self._last_dump_by_trigger.clear()
            self._last_any_dump_mono = -1e9

    def set_paused_tracking(self, paused: bool) -> None:
        """在拟人休息、暂停或网络重连期间挂起卡死计时，避免误报。"""
        now = self._now()
        with self._lock:
            if self._tracking_paused and not paused:
                self._scene_since = now
                self._last_progress_mono = now
            self._tracking_paused = paused

    def record_event(self, kind: str, detail: str, **extra: Any) -> None:
        if not self.enabled:
            return
        try:
            now = self._now()
            wall = self._wall_now()
            entry: dict[str, Any] = {
                "time": wall.strftime("%H:%M:%S.%f")[:-3],
                "t_rel": round(max(0.0, now - self._started_mono), 2),
                "kind": kind,
                "detail": detail,
            }
            if extra:
                entry.update(extra)
            with self._lock:
                self._events.append(entry)
        except Exception:
            pass

    def record_progress(self, battles: int, stamina: int) -> None:
        if not self.enabled:
            return
        now = self._now()
        with self._lock:
            if battles != self._last_battles or stamina != self._last_stamina:
                self._last_battles = battles
                self._last_stamina = stamina
                self._last_progress_mono = now

    def record_frame(
        self, scene_name: str, frame: Optional[np.ndarray]
    ) -> None:
        if not self.enabled:
            return
        try:
            now = self._now()
            wall = self._wall_now()
            prev_scene: Optional[str] = None
            with self._lock:
                if scene_name != self._last_scene:
                    prev_scene = self._last_scene
                    self._last_scene = scene_name
                    self._scene_since = now

                if isinstance(frame, np.ndarray) and frame.size > 0:
                    should_buffer = (
                        scene_name != self._last_buffered_scene
                        or (now - self._last_buffered_mono) >= self._min_frame_interval
                    )
                    item = _BufferedFrame(
                        wall_time=wall,
                        mono_time=now,
                        scene_name=scene_name,
                        image=frame.copy() if should_buffer else frame,
                    )
                    self._latest_frame = item
                    if should_buffer:
                        self._frames.append(item)
                        self._last_buffered_scene = scene_name
                        self._last_buffered_mono = now

            if prev_scene is not None:
                self.record_event("scene", f"{prev_scene} -> {scene_name}")
        except Exception:
            pass

    def check_stuck(
        self,
        *,
        snapshot: Optional[dict[str, Any]] = None,
        task_info: Optional[dict[str, Any]] = None,
    ) -> Optional[Path]:
        """检查是否长时间滞留 UNKNOWN 或非战斗同场景无进展，触发时静默留存现场。"""
        if not self.enabled:
            return None
        now = self._now()
        with self._lock:
            if self._tracking_paused:
                return None
            scene = self._last_scene
            unknown_dur = now - self._scene_since
            stall_dur = now - max(self._scene_since, self._last_progress_mono)

        if scene == "UNKNOWN" and unknown_dur >= self._unknown_stuck_seconds:
            return self.dump_incident(
                "stuck_unknown",
                detail=f"连续滞留 UNKNOWN 场景 {unknown_dur:.1f}s",
                snapshot=snapshot,
                task_info=task_info,
            )
        if (
            scene not in ("UNKNOWN", "BATTLE_RUNNING")
            and stall_dur >= self._same_scene_stuck_seconds
        ):
            return self.dump_incident(
                "stuck_stall",
                detail=f"停留在 {scene} 场景且无战绩/体力变化达 {stall_dur:.1f}s",
                snapshot=snapshot,
                task_info=task_info,
            )
        return None

    def should_dump_manual_stop(self) -> bool:
        if not self.enabled:
            return False
        now = self._now()
        with self._lock:
            ran_long_enough = (now - self._started_mono) >= self._manual_stop_min_runtime
            recently_dumped = (now - self._last_any_dump_mono) < 10.0
            has_context = bool(self._frames or self._latest_frame or self._events)
            return ran_long_enough and not recently_dumped and has_context

    def dump_incident(
        self,
        trigger: str,
        *,
        detail: str = "",
        tb: str = "",
        snapshot: Optional[dict[str, Any]] = None,
        task_info: Optional[dict[str, Any]] = None,
        force: bool = False,
    ) -> Optional[Path]:
        """将当前内存中的最近截图、操作轨迹、日志与状态快照写入 `logs/incidents/`。"""
        if not self.enabled or self.base_dir is None:
            return None

        now = self._now()
        slug = _sanitize_slug(trigger)
        with self._lock:
            if not force:
                last_t = self._last_dump_by_trigger.get(slug, -1e9)
                if (now - last_t) < self._trigger_cooldown:
                    return None
            self._last_dump_by_trigger[slug] = now
            self._last_any_dump_mono = now
            frames = list(self._frames)
            latest = self._latest_frame
            events = list(self._events)
            logs = self._log_handler.snapshot_lines()
            last_scene = self._last_scene
            uptime = round(max(0.0, now - self._started_mono), 2)

        try:
            wall = self._wall_now()
            self.base_dir.mkdir(parents=True, exist_ok=True)
            dir_name = f"{wall.strftime('%Y%m%d_%H%M%S')}_{slug}"
            incident_dir = self.base_dir / dir_name
            suffix = 1
            while incident_dir.exists():
                incident_dir = self.base_dir / f"{dir_name}_{suffix}"
                suffix += 1
            frames_dir = incident_dir / "frames"
            frames_dir.mkdir(parents=True, exist_ok=True)

            saved_frames: list[dict[str, Any]] = []
            for idx, item in enumerate(frames, start=1):
                fname = (
                    f"{idx:02d}_{item.wall_time.strftime('%H%M%S')}_"
                    f"{_sanitize_slug(item.scene_name)}.jpg"
                )
                fpath = frames_dir / fname
                _write_image_unicode(
                    fpath,
                    item.image,
                    [int(cv2.IMWRITE_JPEG_QUALITY), 88],
                )
                saved_frames.append(
                    {
                        "file": f"frames/{fname}",
                        "time": item.wall_time.strftime("%H:%M:%S.%f")[:-3],
                        "scene": item.scene_name,
                    }
                )

            if latest is not None:
                latest_name = (
                    f"latest_{latest.wall_time.strftime('%H%M%S')}_"
                    f"{_sanitize_slug(latest.scene_name)}.png"
                )
                latest_path = frames_dir / latest_name
                _write_image_unicode(latest_path, latest.image)
                saved_frames.append(
                    {
                        "file": f"frames/{latest_name}",
                        "time": latest.wall_time.strftime("%H:%M:%S.%f")[:-3],
                        "scene": latest.scene_name,
                        "is_latest_lossless": True,
                    }
                )

            summary = {
                "timestamp": wall.isoformat(timespec="seconds"),
                "trigger": trigger,
                "detail": detail,
                "uptime_seconds": uptime,
                "last_scene": last_scene,
                "snapshot": snapshot or {},
                "active_task": task_info or {},
                "traceback": tb,
                "frames": saved_frames,
                "recent_events": events,
            }
            (incident_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            (incident_dir / "recent_logs.txt").write_text(
                "\n".join(logs),
                encoding="utf-8",
            )

            self._prune_old_incidents()
            logger.debug("已静默保存调试现场: %s", incident_dir)
            return incident_dir
        except Exception:
            return None

    def _prune_old_incidents(self) -> None:
        if self.base_dir is None or not self.base_dir.is_dir():
            return
        try:
            dirs = sorted(
                (p for p in self.base_dir.iterdir() if p.is_dir()),
                key=lambda p: p.name,
            )
            excess = len(dirs) - self._max_incidents
            for old_dir in dirs[: max(0, excess)]:
                shutil.rmtree(old_dir, ignore_errors=True)
        except Exception:
            pass
