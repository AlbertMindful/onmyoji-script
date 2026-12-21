"""阴阳师游戏素材初始化脚手架（完全独立于 onmyoji 模块）。

支持在同一张整图上混合标注静态素材（不规则多边形 / 矩形）与 OCR 区域（OcrTemplate 矩形），
并自动导出区分颜色与标记（[1]S / [2]O）的核对整图、regions.json、裁剪 PNG 与 OcrTemplate 列表。

用法示例：
    1. 交互式混合标注（推荐，一套窗口内按 1/2/3 切换 静态多边形 / 静态矩形 / OCR矩形）：
       .venv/bin/python scripts/init_assets.py --pick --scene courtyard
       # 也可直接基于本地已有整图采集（无需连模拟器）：
       .venv/bin/python scripts/init_assets.py --pick --image src/onmyoji/assets/courtyard_expanded.png

    2. 仅采集 OCR 矩形（快捷入口）：
       .venv/bin/python scripts/init_assets.py --pick-ocr --scene courtyard

    3. 修改 regions.json 里的 filename 后，一键批量复制静态素材到 src/onmyoji/assets/：
       .venv/bin/python scripts/init_assets.py --apply scripts/_picked/exploration_map/regions.json

    5. 演练自动采集流水线（不点击模拟器、不写入素材）：
       .venv/bin/python scripts/init_assets.py --dry-run

    6. 正式运行自动采集流水线（请先打开游戏并停留在 Title Screen 界面）：
       .venv/bin/python scripts/init_assets.py --save-preview

    7. 仅运行某一步（调试单个界面时使用）：
       .venv/bin/python scripts/init_assets.py --only courtyard_expanded --save-preview
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import shutil
import sys
import time
from typing import Any, Optional, Union

import adbutils
import cv2
import numpy as np


# =============================================================================
# 数据结构与核心脚手架（通常无需修改）
# =============================================================================

Point2D = tuple[int, int]


@dataclass(frozen=True)
class Region:
    """矩形裁剪区域（左上角 (x1, y1) 到右下角 (x2, y2)，单位：像素）。"""

    x1: int
    y1: int
    x2: int
    y2: int

    @classmethod
    def from_xywh(cls, x: int, y: int, width: int, height: int) -> Region:
        """通过左上角坐标 + 宽高构造区域。"""
        return cls(x, y, x + width, y + height)

    @classmethod
    def from_center(cls, cx: int, cy: int, width: int, height: int) -> Region:
        """通过中心点坐标 + 宽高构造区域。"""
        half_w = width // 2
        half_h = height // 2
        return cls(cx - half_w, cy - half_h, cx + (width - half_w), cy + (height - half_h))

    @property
    def center(self) -> Point2D:
        return ((self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2)

    @property
    def width(self) -> int:
        return self.x2 - self.x1

    @property
    def height(self) -> int:
        return self.y2 - self.y1

    def scaled(self, scale_x: float, scale_y: float) -> Region:
        return Region(
            x1=round(self.x1 * scale_x),
            y1=round(self.y1 * scale_y),
            x2=round(self.x2 * scale_x),
            y2=round(self.y2 * scale_y),
        )

    def validated(self, screen_w: int, screen_h: int) -> Region:
        x1 = max(0, min(self.x1, screen_w))
        y1 = max(0, min(self.y1, screen_h))
        x2 = max(0, min(self.x2, screen_w))
        y2 = max(0, min(self.y2, screen_h))
        if x2 <= x1 or y2 <= y1:
            raise ValueError(
                f"无效矩形裁剪区域 {self}（屏幕分辨率 {screen_w}x{screen_h}）"
            )
        return Region(x1, y1, x2, y2)

    def to_code(self) -> str:
        return f"Region(x1={self.x1}, y1={self.y1}, x2={self.x2}, y2={self.y2})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "rect",
            "x1": self.x1,
            "y1": self.y1,
            "x2": self.x2,
            "y2": self.y2,
            "center": list(self.center),
        }


@dataclass(frozen=True)
class PolygonRegion:
    """不规则多边形裁剪区域（按顺时针或逆时针排列的顶点列表，至少 3 个点）。

    裁剪时会取多边形的最小外接矩形，并将多边形外部区域置为透明（BGRA PNG，Alpha=0）。
    """

    points: tuple[Point2D, ...]

    @property
    def bounding_box(self) -> Region:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return Region(min(xs), min(ys), max(xs), max(ys))

    @property
    def center(self) -> Point2D:
        return self.bounding_box.center

    @property
    def width(self) -> int:
        return self.bounding_box.width

    @property
    def height(self) -> int:
        return self.bounding_box.height

    def scaled(self, scale_x: float, scale_y: float) -> PolygonRegion:
        return PolygonRegion(
            points=tuple(
                (round(x * scale_x), round(y * scale_y)) for x, y in self.points
            )
        )

    def validated(self, screen_w: int, screen_h: int) -> PolygonRegion:
        if len(self.points) < 3:
            raise ValueError(f"多边形至少需要 3 个顶点，当前只有 {len(self.points)} 个")
        clamped = tuple(
            (max(0, min(x, screen_w)), max(0, min(y, screen_h)))
            for x, y in self.points
        )
        poly = PolygonRegion(points=clamped)
        poly.bounding_box.validated(screen_w, screen_h)
        return poly

    def to_code(self) -> str:
        pts_repr = ", ".join(f"({x}, {y})" for x, y in self.points)
        return f"PolygonRegion(points=({pts_repr}))"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "polygon",
            "points": [list(p) for p in self.points],
            "center": list(self.center),
        }


CropArea = Union[Region, PolygonRegion]
TapTarget = Union[Point2D, Region, PolygonRegion]


def area_from_dict(data: dict[str, Any]) -> CropArea:
    """从 regions.json 中的条目反序列化 CropArea。"""
    if data["kind"] == "rect":
        return Region(data["x1"], data["y1"], data["x2"], data["y2"])
    if data["kind"] == "polygon":
        return PolygonRegion(points=tuple((int(p[0]), int(p[1])) for p in data["points"]))
    raise ValueError(f"未知选区类型: {data.get('kind')}")


@dataclass(frozen=True)
class CropSpec:
    """从当前画面裁剪并保存单个素材的规则。

    - area 支持矩形 Region 或不规则多边形 PolygonRegion。
    - transparent=True（默认）时，多边形裁剪输出 4 通道 BGRA 透明 PNG（外部 Alpha=0）；
      设为 False 时输出 3 通道 BGR PNG（多边形外部填充为纯黑）。
    """

    filename: str
    area: CropArea
    transparent: bool = True


@dataclass(frozen=True)
class CaptureStep:
    """单个界面的采集步骤：等待 -> 截屏 -> 保存/裁剪素材 -> 点击前往下一界面。"""

    name: str
    crops: tuple[CropSpec, ...] = ()
    save_full_as: Optional[str] = None
    next_tap: Optional[TapTarget] = None
    wait_before: float = 0.0
    wait_after: float = 2.0


class MuMuClient:
    """对 adbutils 的轻量封装，仅负责截屏与点击。"""

    def __init__(self, serial: Optional[str] = None) -> None:
        self.device = adbutils.device(serial=serial)

    def capture_bgr(self) -> np.ndarray:
        """截取当前模拟器画面并返回 OpenCV BGR 格式 ndarray。"""
        pil_img = self.device.screenshot()
        rgb = np.asarray(pil_img.convert("RGB"))
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)

    def tap(self, x: int, y: int) -> None:
        """点击指定像素坐标。"""
        self.device.shell(f"input tap {x} {y}")


def resolve_scale(
    actual_w: int,
    actual_h: int,
    base_resolution: Optional[tuple[int, int]],
    auto_scale: bool,
) -> tuple[float, float]:
    """校验当前模拟器分辨率与基准分辨率是否一致，必要时计算缩放比例。"""
    if base_resolution is None or base_resolution == (actual_w, actual_h):
        return 1.0, 1.0

    base_w, base_h = base_resolution
    if not auto_scale:
        raise RuntimeError(
            f"模拟器当前分辨率为 {actual_w}x{actual_h}，"
            f"与配置的 BASE_RESOLUTION={base_w}x{base_h} 不一致。\n"
            f"请调整 MuMu 分辨率，或在命令行加上 --auto-scale 开启等比缩放。"
        )
    return actual_w / base_w, actual_h / base_h


def resolve_tap_point(
    target: TapTarget, scale_x: float, scale_y: float
) -> Point2D:
    """把 Region / PolygonRegion / (x, y) 解析为缩放后的点击坐标。"""
    if isinstance(target, (Region, PolygonRegion)):
        return target.scaled(scale_x, scale_y).center
    return (round(target[0] * scale_x), round(target[1] * scale_y))


def dedupe_consecutive_points(points: list[Point2D]) -> tuple[Point2D, ...]:
    """去除连续重复点击产生的冗余顶点。"""
    cleaned: list[Point2D] = []
    for pt in points:
        if not cleaned or cleaned[-1] != pt:
            cleaned.append(pt)
    if len(cleaned) > 1 and cleaned[0] == cleaned[-1]:
        cleaned.pop()
    return tuple(cleaned)


def crop_area_from_screen(
    screen: np.ndarray, area: CropArea, transparent: bool = True
) -> np.ndarray:
    """从整图中裁剪出矩形或不规则多边形区域。

    - Region：直接返回 BGR 子图。
    - PolygonRegion：按外接矩形裁剪，并将多边形外像素置透明（BGRA）或置黑（BGR）。
    """
    if isinstance(area, Region):
        return screen[area.y1 : area.y2, area.x1 : area.x2].copy()

    bbox = area.bounding_box
    patch = screen[bbox.y1 : bbox.y2, bbox.x1 : bbox.x2].copy()

    local_pts = np.array(
        [(x - bbox.x1, y - bbox.y1) for x, y in area.points],
        dtype=np.int32,
    )
    mask = np.zeros((bbox.height, bbox.width), dtype=np.uint8)
    cv2.fillPoly(mask, [local_pts], 255)

    patch[mask == 0] = 0

    if transparent:
        bgra = cv2.cvtColor(patch, cv2.COLOR_BGR2BGRA)
        bgra[:, :, 3] = mask
        return bgra

    return patch


def save_image(path: Path, image: np.ndarray) -> None:
    """保存 BGR 或 BGRA 图像到指定路径（自动创建父目录，兼容中文路径）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(path.suffix or ".png", image)
    if not ok:
        raise RuntimeError(f"编码图像失败: {path}")
    encoded.tofile(str(path))


def draw_preview(
    screen: np.ndarray,
    labeled_areas: list[tuple[str, CropArea]],
    tap_point: Optional[Point2D] = None,
) -> np.ndarray:
    """在整图上画出所有裁剪区域（矩形/不规则多边形）与下一步点击点，便于肉眼核对。"""
    canvas = screen.copy()
    overlay = screen.copy()

    for label, area in labeled_areas:
        if isinstance(area, Region):
            cv2.rectangle(canvas, (area.x1, area.y1), (area.x2, area.y2), (0, 255, 0), 2)
            text_x, text_y = area.x1, max(22, area.y1 - 8)
        else:
            pts = np.array(area.points, dtype=np.int32)
            cv2.fillPoly(overlay, [pts], (0, 255, 0))
            cv2.polylines(canvas, [pts], isClosed=True, color=(0, 255, 0), thickness=2)
            bbox = area.bounding_box
            text_x, text_y = bbox.x1, max(22, bbox.y1 - 8)

        cv2.putText(
            canvas, label, (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 3, cv2.LINE_AA,
        )
        cv2.putText(
            canvas, label, (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 1, cv2.LINE_AA,
        )

    cv2.addWeighted(overlay, 0.25, canvas, 0.75, 0, canvas)

    if tap_point is not None:
        cv2.circle(canvas, tap_point, 8, (0, 0, 255), -1)
        cv2.putText(
            canvas,
            f"TAP {tap_point}",
            (tap_point[0] + 10, tap_point[1] + 5),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (0, 0, 255),
            2,
            cv2.LINE_AA,
        )
    return canvas


def build_snippet(scene_name: str, items: list[dict[str, Any]]) -> str:
    """根据导出的选区条目生成可直接粘贴进 CAPTURE_STEPS 的 Python 代码片段。"""
    lines = [
        f"CaptureStep(",
        f'    name="{scene_name}",',
        f'    save_full_as="{scene_name}.png",',
        f"    crops=(",
    ]
    for item in items:
        area = area_from_dict(item)
        lines.append(f'        CropSpec("{item["filename"]}", {area.to_code()}),')
    lines.extend([
        "    ),",
        "    next_tap=None,",
        "    wait_after=2.0,",
        ")",
    ])
    return "\n".join(lines) + "\n"


def export_pick_session(
    screen: np.ndarray,
    scene_name: str,
    picked_areas: list[CropArea],
    pick_dir: Path,
) -> None:
    """将一次 --pick 会话自动落盘：裁剪图、带编号整图、regions.json 与 snippet.py。"""
    if not picked_areas:
        print("未确认任何选区，已退出。")
        return

    h, w = screen.shape[:2]
    pick_dir.mkdir(parents=True, exist_ok=True)
    save_image(pick_dir / "raw_full.png", screen)

    items: list[dict[str, Any]] = []
    labeled_areas: list[tuple[str, CropArea]] = []

    for idx, area in enumerate(picked_areas, start=1):
        temp_name = f"{idx:02d}.png"
        cropped = crop_area_from_screen(screen, area, transparent=True)
        save_image(pick_dir / temp_name, cropped)

        entry = {
            "index": idx,
            "temp_file": temp_name,
            "filename": temp_name,  # 后续改这里的名字后跑 --apply 即可批量重命名导出
            **area.to_dict(),
        }
        items.append(entry)
        labeled_areas.append((f"[{idx}]", area))

    labeled_img = draw_preview(screen, labeled_areas)
    save_image(pick_dir / "labeled_full.png", labeled_img)

    manifest = {
        "scene": scene_name,
        "resolution": [w, h],
        "items": items,
    }
    manifest_path = pick_dir / "regions.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    snippet_path = pick_dir / "snippet.py"
    snippet_path.write_text(build_snippet(scene_name, items), encoding="utf-8")

    print(f"\n已自动导出 {len(items)} 个素材到: {pick_dir}")
    print(f"  - 编号核对整图: {pick_dir / 'labeled_full.png'}")
    print(f"  - 选区配置文件: {manifest_path}")
    print(f"  - 可粘贴代码段: {snippet_path}")
    print(
        f"\n下一步：修改 {manifest_path} 中的 filename（或把 labeled_full.png 发给助手帮你批量命名），"
        f"然后运行：\n  .venv/bin/python scripts/init_assets.py --apply {manifest_path}"
    )


def apply_manifest(manifest_path: Path, output_dir: Path) -> None:
    """读取 regions.json，按其中的 filename 批量复制静态素材到目标目录并刷新 snippet.py。"""
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    pick_dir = manifest_path.parent
    scene_name = data["scene"]
    items = data["items"]
    static_items = [item for item in items if item.get("usage", "static") == "static"]

    output_dir.mkdir(parents=True, exist_ok=True)
    raw_full = pick_dir / "raw_full.png"
    screen = cv2.imread(str(raw_full)) if raw_full.exists() else None
    labeled_areas: list[tuple[str, CropArea]] = []

    for item in static_items:
        src_file = pick_dir / item["temp_file"]
        dst_file = output_dir / item["filename"]
        if src_file.exists():
            shutil.copy2(src_file, dst_file)
        elif screen is not None:
            area = area_from_dict(item)
            cropped = crop_area_from_screen(screen, area, transparent=True)
            save_image(dst_file, cropped)
        else:
            raise FileNotFoundError(f"找不到源文件 {src_file} 或 {raw_full}")

        labeled_areas.append((item["filename"], area_from_dict(item)))
        print(f"  ✓ {item['temp_file']} -> {dst_file}")

    snippet_path = pick_dir / "snippet.py"
    snippet_path.write_text(build_snippet(scene_name, static_items), encoding="utf-8")

    if screen is not None:
        named_preview = draw_preview(screen, labeled_areas)
        save_image(pick_dir / "named_preview.png", named_preview)
        print(f"  ✓ 命名核对预览图: {pick_dir / 'named_preview.png'}")

    print(f"  ✓ 代码片段已更新: {snippet_path}")
    print(f"\n完成！共导出 {len(static_items)} 个静态素材到 {output_dir}")


@dataclass(frozen=True)
class PickedItem:
    """混合标注模式下确认的单条选区（静态素材或 OCR 区域）。"""

    usage: str  # "static" | "ocr"
    area: CropArea
    text_hint: str = ""
    score: Optional[float] = None


def draw_mixed_preview(
    screen: np.ndarray,
    items: list[PickedItem],
) -> np.ndarray:
    """绘制混合标注整图：静态元素用绿色 [i]S，OCR 元素用品红色 [i]O。"""
    canvas = screen.copy()
    overlay = screen.copy()

    for idx, item in enumerate(items, start=1):
        is_ocr = item.usage == "ocr"
        color = (255, 0, 255) if is_ocr else (0, 255, 0)
        tag = f"[{idx}]O" if is_ocr else f"[{idx}]S"

        if isinstance(item.area, Region):
            cv2.rectangle(overlay, (item.area.x1, item.area.y1), (item.area.x2, item.area.y2), color, -1)
            cv2.rectangle(canvas, (item.area.x1, item.area.y1), (item.area.x2, item.area.y2), color, 2)
            text_x, text_y = item.area.x1, max(24, item.area.y1 - 6)
        else:
            pts = np.array(item.area.points, dtype=np.int32)
            cv2.fillPoly(overlay, [pts], color)
            cv2.polylines(canvas, [pts], isClosed=True, color=color, thickness=2)
            bbox = item.area.bounding_box
            text_x, text_y = bbox.x1, max(24, bbox.y1 - 6)

        cv2.putText(canvas, tag, (text_x, text_y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(canvas, tag, (text_x, text_y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2, cv2.LINE_AA)

    cv2.addWeighted(overlay, 0.22, canvas, 0.78, 0, canvas)
    return canvas


def export_mixed_pick_session(
    screen: np.ndarray,
    scene_name: str,
    picked_items: list[PickedItem],
    pick_dir: Path,
) -> None:
    """统一导出混合标注会话：raw_full.png、labeled_full.png、regions.json、静态裁剪图、snippet.py 与 ocr_templates.py。"""
    if not picked_items:
        print("未确认任何选区，已退出。")
        return

    h, w = screen.shape[:2]
    pick_dir.mkdir(parents=True, exist_ok=True)
    save_image(pick_dir / "raw_full.png", screen)

    manifest_items: list[dict[str, Any]] = []
    static_items: list[dict[str, Any]] = []
    ocr_lines: list[str] = []

    for idx, item in enumerate(picked_items, start=1):
        if item.usage == "ocr":
            assert isinstance(item.area, Region)
            code = format_ocr_template(item.area)
            hint = f"  # [{idx}]O {item.text_hint}" if item.text_hint else f"  # [{idx}]O"
            ocr_lines.append(f"{code}{hint}")
            manifest_items.append({
                "index": idx,
                "tag": f"[{idx}]O",
                "usage": "ocr",
                "text_hint": item.text_hint,
                "score": round(item.score, 4) if item.score is not None else None,
                "top_left": [item.area.x1, item.area.y1],
                "bottom_right": [item.area.x2, item.area.y2],
                "code": code,
                **item.area.to_dict(),
            })
        else:
            temp_name = f"{idx:02d}.png"
            cropped = crop_area_from_screen(screen, item.area, transparent=True)
            save_image(pick_dir / temp_name, cropped)
            entry = {
                "index": idx,
                "tag": f"[{idx}]S",
                "usage": "static",
                "temp_file": temp_name,
                "filename": temp_name,
                **item.area.to_dict(),
            }
            manifest_items.append(entry)
            static_items.append(entry)

    labeled_img = draw_mixed_preview(screen, picked_items)
    save_image(pick_dir / "labeled_full.png", labeled_img)

    manifest_path = pick_dir / "regions.json"
    manifest = {
        "scene": scene_name,
        "resolution": [w, h],
        "items": manifest_items,
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if static_items:
        snippet_path = pick_dir / "snippet.py"
        snippet_path.write_text(build_snippet(scene_name, static_items), encoding="utf-8")
    if ocr_lines:
        ocr_path = pick_dir / "ocr_templates.py"
        ocr_path.write_text("\n".join(ocr_lines) + "\n", encoding="utf-8")

    print(f"\n已导出 {len(picked_items)} 个选区到: {pick_dir}（静态 {len(static_items)} 个，OCR {len(ocr_lines)} 个）")
    print(f"  - 核对整图:   {pick_dir / 'labeled_full.png'}  （绿=[i]S 静态，紫=[i]O OCR）")
    print(f"  - 选区清单:   {manifest_path}")
    if static_items:
        print(f"  - 静态片段:   {pick_dir / 'snippet.py'}")
    if ocr_lines:
        print(f"  - OCR 列表:   {pick_dir / 'ocr_templates.py'}")
        print("\n=== OCR 模板预览 ===")
        for line in ocr_lines:
            print(line)


def run_mixed_picker(
    screen: np.ndarray,
    scene_name: str,
    pick_dir: Path,
    use_ocr: bool = True,
) -> None:
    """统一混合标注工具：同一窗口内按 1/2/3 切换 静态多边形 / 静态矩形 / OCR矩形。"""
    h, w = screen.shape[:2]
    ocr = None  # 仅在首次确认 OCR 选区时懒加载，避免启动卡顿
    ocr_loaded = False

    modes = (
        ("static_poly", "[1] Static Poly (LClick points)", (0, 255, 0)),
        ("static_rect", "[2] Static Rect (Drag box)", (255, 255, 0)),
        ("ocr_rect", "[3] OCR Rect (Drag box)", (255, 0, 255)),
    )
    mode_idx = 0

    print(f"当前画面分辨率: BASE_RESOLUTION = ({w}, {h})")
    print(f"本次混合选区将导出至: {pick_dir}")
    print("操作说明（同一窗口混合标注 静态元素 与 OCR 区域）：")
    print("  - 1 键：静态不规则多边形（左键逐点描边，右键/z 撤销上一点）")
    print("  - 2 键：静态矩形（左键拖拽拉框）")
    print("  - 3 键：OCR 矩形（左键拖拽拉框，自动识别参考文字）")
    print("  - Tab 键：在 1 / 2 / 3 模式间循环切换")
    print("  - Enter / Space：确认当前选区")
    print("  - r 键：清空当前未确认的选区；u 键：撤销上一个已确认的选区")
    print("  - ESC / q 键：结束并统一导出 labeled_full.png + regions.json\n")

    current_pts: list[Point2D] = []
    drag_start: Optional[Point2D] = None
    drag_end: Optional[Point2D] = None
    is_dragging = False
    mouse_pos: Optional[Point2D] = None
    confirmed_items: list[PickedItem] = []

    window_name = "Mixed Picker (1:StaticPoly  2:StaticRect  3:OCRRect  Enter:Confirm  u:Undo  ESC:Save)"

    def clear_draft() -> None:
        nonlocal drag_start, drag_end, is_dragging
        current_pts.clear()
        drag_start = None
        drag_end = None
        is_dragging = False

    def on_mouse(event: int, x: int, y: int, _flags: int, _param: object) -> None:
        nonlocal mouse_pos, drag_start, drag_end, is_dragging
        mouse_pos = (x, y)
        mode_key = modes[mode_idx][0]
        if mode_key == "static_poly":
            if event == cv2.EVENT_LBUTTONDOWN:
                current_pts.append((x, y))
            elif event == cv2.EVENT_RBUTTONDOWN and current_pts:
                current_pts.pop()
        else:
            if event == cv2.EVENT_LBUTTONDOWN:
                drag_start = (x, y)
                drag_end = (x, y)
                is_dragging = True
            elif event == cv2.EVENT_MOUSEMOVE and is_dragging:
                drag_end = (x, y)
            elif event == cv2.EVENT_LBUTTONUP and is_dragging:
                drag_end = (x, y)
                is_dragging = False
            elif event == cv2.EVENT_RBUTTONDOWN:
                drag_start = None
                drag_end = None
                is_dragging = False

    cv2.namedWindow(window_name, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(window_name, on_mouse)

    while True:
        canvas = draw_mixed_preview(screen, confirmed_items) if confirmed_items else screen.copy()
        overlay = canvas.copy()
        mode_key, mode_label, mode_color = modes[mode_idx]

        # 绘制正在操作中的草稿选区
        if mode_key == "static_poly" and current_pts:
            pts_arr = np.array(current_pts, dtype=np.int32)
            if len(current_pts) >= 3:
                cv2.fillPoly(overlay, [pts_arr], mode_color)
            if len(current_pts) >= 2:
                cv2.polylines(canvas, [pts_arr], isClosed=False, color=mode_color, thickness=2)
            if mouse_pos is not None:
                cv2.line(canvas, current_pts[-1], mouse_pos, (0, 220, 255), 1, cv2.LINE_AA)
            for pt in current_pts:
                cv2.circle(canvas, pt, 4, (0, 0, 255), -1)
            cv2.addWeighted(overlay, 0.25, canvas, 0.75, 0, canvas)
        elif mode_key != "static_poly" and drag_start is not None and drag_end is not None:
            cv2.rectangle(overlay, drag_start, drag_end, mode_color, -1)
            cv2.rectangle(canvas, drag_start, drag_end, mode_color, 2)
            cv2.addWeighted(overlay, 0.25, canvas, 0.75, 0, canvas)

        # 顶部状态栏 HUD
        hud_bar = canvas.copy()
        cv2.rectangle(hud_bar, (0, 0), (w, 34), (20, 20, 20), -1)
        cv2.addWeighted(hud_bar, 0.72, canvas, 0.28, 0, canvas)
        hud_text = (
            f"MODE: {mode_label}  |  Confirmed: {len(confirmed_items)}  |  "
            f"1:Poly  2:Rect  3:OCR  Enter:OK  u:Undo  ESC:Save"
        )
        cv2.putText(canvas, hud_text, (12, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.58, mode_color, 2, cv2.LINE_AA)
        cv2.imshow(window_name, canvas)

        key = cv2.waitKey(20) & 0xFF
        if key in (27, ord("q")):
            break
        elif key == ord("1"):
            mode_idx = 0
            clear_draft()
        elif key == ord("2"):
            mode_idx = 1
            clear_draft()
        elif key == ord("3"):
            mode_idx = 2
            clear_draft()
        elif key == 9:  # Tab
            mode_idx = (mode_idx + 1) % len(modes)
            clear_draft()
        elif key in (ord("z"), 8, 127):
            if mode_key == "static_poly" and current_pts:
                current_pts.pop()
            else:
                clear_draft()
        elif key == ord("r"):
            clear_draft()
        elif key == ord("u"):
            if confirmed_items:
                removed = confirmed_items.pop()
                print(f"已撤销上一条 [{len(confirmed_items) + 1}] ({removed.usage})")
        elif key in (13, 10, 32):
            if mode_key == "static_poly":
                cleaned = dedupe_consecutive_points(current_pts)
                if len(cleaned) < 3:
                    print("提示：多边形至少需要 3 个不重复顶点。")
                    continue
                poly = PolygonRegion(points=cleaned).validated(w, h)
                confirmed_items.append(PickedItem(usage="static", area=poly))
                idx = len(confirmed_items)
                print(f"[{idx}]S 静态多边形 {poly.width}x{poly.height} 中心={poly.center}")
                clear_draft()
            else:
                if drag_start is None or drag_end is None:
                    print("提示：请先按住鼠标左键拖拽出一个矩形区域。")
                    continue
                x1, x2 = sorted((drag_start[0], drag_end[0]))
                y1, y2 = sorted((drag_start[1], drag_end[1]))
                if x2 - x1 < 2 or y2 - y1 < 2:
                    print("提示：矩形区域过小，请重新拖拽。")
                    continue
                reg = Region(x1, y1, x2, y2).validated(w, h)
                if mode_key == "static_rect":
                    confirmed_items.append(PickedItem(usage="static", area=reg))
                    idx = len(confirmed_items)
                    print(f"[{idx}]S 静态矩形 {reg.to_code()}")
                else:
                    if use_ocr and not ocr_loaded:
                        ocr = _load_rapid_ocr()
                        ocr_loaded = True
                    text_hint, score = recognize_roi_text(ocr, crop_area_from_screen(screen, reg))
                    confirmed_items.append(PickedItem(usage="ocr", area=reg, text_hint=text_hint, score=score))
                    idx = len(confirmed_items)
                    hint = f"  # {text_hint} ({score:.3f})" if text_hint and score is not None else ""
                    print(f"[{idx}]O {format_ocr_template(reg)}{hint}")
                clear_draft()

    cv2.destroyAllWindows()
    export_mixed_pick_session(screen, scene_name, confirmed_items, pick_dir)


def run_rect_picker(
    screen: np.ndarray, scene_name: str, pick_dir: Path
) -> None:
    """交互式矩形框选工具：框完退出后自动保存裁剪图、编号整图与配置文件。"""
    h, w = screen.shape[:2]
    print(f"当前画面分辨率: BASE_RESOLUTION = ({w}, {h})")
    print(f"本次选区将自动导出至: {pick_dir}")
    print("操作说明：鼠标拖拽框选矩形 -> Enter/Space 确认 -> ESC/c 结束并导出。\n")

    window_name = "Rect Picker (Enter/Space: confirm, ESC/c: finish)"
    confirmed_areas: list[CropArea] = []
    while True:
        x, y, rw, rh = cv2.selectROI(window_name, screen, showCrosshair=True, fromCenter=False)
        if rw == 0 or rh == 0:
            break
        region = Region.from_xywh(int(x), int(y), int(rw), int(rh))
        confirmed_areas.append(region)
        print(f"[{len(confirmed_areas)}] 已记录 {region.to_code()}")

    cv2.destroyAllWindows()
    export_pick_session(screen, scene_name, confirmed_areas, pick_dir)


def format_ocr_template(region: Region) -> str:
    """格式化为单行 OcrTemplate(roi=(Point(x1, y1), Point(x2, y2))) 代码。"""
    return f"OcrTemplate(roi=(Point({region.x1}, {region.y1}), Point({region.x2}, {region.y2})))"


def _load_rapid_ocr() -> Any:
    """按需加载 rapidocr_onnxruntime（仅用于在注释中提供识别参考文本，保持脚本零强制依赖）。"""
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        print("提示：未检测到 rapidocr_onnxruntime，将跳过参考文本识别。")
        return None
    return RapidOCR()


def recognize_roi_text(ocr: Any, roi_img: np.ndarray) -> tuple[str, Optional[float]]:
    """对裁剪出的矩形 ROI 执行 OCR，返回拼接文本与平均置信度（作为注释参考）。"""
    if ocr is None:
        return "", None
    result, _ = ocr(roi_img)
    if not result:
        return "", None
    texts = [str(item[1]).strip() for item in result if len(item) >= 2 and str(item[1]).strip()]
    scores = [float(item[2]) for item in result if len(item) >= 3]
    avg_score = sum(scores) / len(scores) if scores else None
    return "".join(texts), avg_score


def export_ocr_pick_session(
    screen: np.ndarray,
    scene_name: str,
    picked_items: list[tuple[Region, str, Optional[float]]],
    pick_dir: Path,
) -> None:
    """导出 OCR 矩形采集结果：终端逐行打印 OcrTemplate(...)，并落盘 ocr_templates.py、预览图与 JSON。"""
    if not picked_items:
        print("未确认任何 OCR 区域，已退出。")
        return

    h, w = screen.shape[:2]
    pick_dir.mkdir(parents=True, exist_ok=True)
    save_image(pick_dir / "raw_full.png", screen)

    template_lines: list[str] = []
    labeled_areas: list[tuple[str, CropArea]] = []
    json_items: list[dict[str, Any]] = []

    for idx, (region, text, score) in enumerate(picked_items, start=1):
        code = format_ocr_template(region)
        hint = f"  # [{idx}] {text}" if text else f"  # [{idx}]"
        template_lines.append(f"{code}{hint}")
        labeled_areas.append((f"[{idx}]", region))
        json_items.append({
            "index": idx,
            "text_hint": text,
            "score": round(score, 4) if score is not None else None,
            "top_left": [region.x1, region.y1],
            "bottom_right": [region.x2, region.y2],
            "code": code,
        })

    labeled_img = draw_preview(screen, labeled_areas)
    save_image(pick_dir / "labeled_full.png", labeled_img)

    templates_path = pick_dir / "ocr_templates.py"
    templates_path.write_text("\n".join(template_lines) + "\n", encoding="utf-8")

    manifest_path = pick_dir / "ocr_regions.json"
    manifest = {
        "scene": scene_name,
        "resolution": [w, h],
        "items": json_items,
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("\n=== 采集结果（可直接复制到 scenes.py / mapping.py） ===")
    for line in template_lines:
        print(line)
    print(f"\n已保存 {len(template_lines)} 条 OcrTemplate 到: {pick_dir}")
    print(f"  - OcrTemplate 列表: {templates_path}")
    print(f"  - 编号核对整图:     {pick_dir / 'labeled_full.png'}")
    print(f"  - 结构化记录:       {manifest_path}")


def run_ocr_picker(
    screen: np.ndarray,
    scene_name: str,
    pick_dir: Path,
    use_ocr: bool = True,
) -> None:
    """交互式 OCR 矩形采集工具：框选矩形并逐行输出 OcrTemplate(roi=(Point(...), Point(...)))。"""
    h, w = screen.shape[:2]
    ocr = _load_rapid_ocr() if use_ocr else None
    print(f"当前画面分辨率: BASE_RESOLUTION = ({w}, {h})")
    print(f"本次 OCR 选区将导出至: {pick_dir}")
    print("操作说明：鼠标拖拽框选文本矩形 -> Enter/Space 确认 -> ESC/c 结束并输出全部 OcrTemplate。\n")

    window_name = "OCR Template Picker (Enter/Space: confirm, ESC/c: finish)"
    picked_items: list[tuple[Region, str, Optional[float]]] = []

    while True:
        labeled = [(f"[{i}]", reg) for i, (reg, _, _) in enumerate(picked_items, start=1)]
        canvas = draw_preview(screen, labeled) if labeled else screen
        x, y, rw, rh = cv2.selectROI(window_name, canvas, showCrosshair=True, fromCenter=False)
        if rw == 0 or rh == 0:
            break
        region = Region.from_xywh(int(x), int(y), int(rw), int(rh)).validated(w, h)
        roi_img = crop_area_from_screen(screen, region)
        text, score = recognize_roi_text(ocr, roi_img)
        picked_items.append((region, text, score))

        idx = len(picked_items)
        hint = f"  # [{idx}] {text} ({score:.3f})" if text and score is not None else f"  # [{idx}]"
        print(f"{format_ocr_template(region)}{hint}")

    cv2.destroyAllWindows()
    export_ocr_pick_session(screen, scene_name, picked_items, pick_dir)


def run_pipeline(
    steps: tuple[CaptureStep, ...],
    output_dir: Path,
    base_resolution: Optional[tuple[int, int]],
    serial: Optional[str] = None,
    auto_scale: bool = False,
    dry_run: bool = False,
    save_preview: bool = False,
    preview_dir: Optional[Path] = None,
    only_step: Optional[str] = None,
) -> None:
    """按顺序执行素材采集流水线。"""
    selected_steps = (
        tuple(s for s in steps if s.name == only_step) if only_step else steps
    )
    if not selected_steps:
        available = ", ".join(s.name for s in steps) or "(空)"
        raise ValueError(f"未找到步骤 '{only_step}'，可用步骤: {available}")

    if dry_run:
        print(f"[DRY-RUN] 输出目录: {output_dir}")
        print(f"[DRY-RUN] 基准分辨率: {base_resolution}")
        for i, step in enumerate(selected_steps, start=1):
            print(f"\n步骤 {i}/{len(selected_steps)}: {step.name}")
            if step.wait_before > 0:
                print(f"  - 截屏前等待 {step.wait_before}s")
            if step.save_full_as:
                print(f"  - 保存整图 -> {output_dir / step.save_full_as}")
            for crop in step.crops:
                kind = (
                    f"多边形({len(crop.area.points)}点, 透明={crop.transparent})"
                    if isinstance(crop.area, PolygonRegion)
                    else "矩形"
                )
                print(f"  - 裁剪[{kind}] -> {output_dir / crop.filename}")
            if step.next_tap is not None:
                pt = resolve_tap_point(step.next_tap, 1.0, 1.0)
                print(f"  - 点击 {pt}，随后等待 {step.wait_after}s")
        return

    client = MuMuClient(serial=serial)
    first_frame = client.capture_bgr()
    screen_h, screen_w = first_frame.shape[:2]
    scale_x, scale_y = resolve_scale(screen_w, screen_h, base_resolution, auto_scale)
    print(f"已连接模拟器，当前分辨率: {screen_w}x{screen_h}（缩放系数: {scale_x:.3f}, {scale_y:.3f}）")
    print(f"素材输出目录: {output_dir}\n")

    for i, step in enumerate(selected_steps, start=1):
        print(f"[{i}/{len(selected_steps)}] 执行步骤: {step.name}")
        if step.wait_before > 0:
            time.sleep(step.wait_before)

        screen = client.capture_bgr()
        cur_h, cur_w = screen.shape[:2]

        if step.save_full_as:
            full_path = output_dir / step.save_full_as
            save_image(full_path, screen)
            print(f"  ✓ 保存整图: {full_path.name}")

        preview_items: list[tuple[str, CropArea]] = []
        for crop in step.crops:
            area = crop.area.scaled(scale_x, scale_y).validated(cur_w, cur_h)
            cropped = crop_area_from_screen(screen, area, transparent=crop.transparent)
            out_path = output_dir / crop.filename
            save_image(out_path, cropped)
            preview_items.append((crop.filename, area))
            ch = "BGRA" if cropped.shape[2] == 4 else "BGR"
            print(f"  ✓ 裁剪保存: {out_path.name} ({area.width}x{area.height}, {ch})")

        tap_point: Optional[Point2D] = None
        if step.next_tap is not None:
            tap_point = resolve_tap_point(step.next_tap, scale_x, scale_y)

        if save_preview and preview_dir is not None:
            preview_img = draw_preview(screen, preview_items, tap_point)
            preview_path = preview_dir / f"{i:02d}_{step.name}.png"
            save_image(preview_path, preview_img)
            print(f"  ✓ 预览图已保存: {preview_path}")

        if tap_point is not None:
            client.tap(*tap_point)
            print(f"  → 点击 {tap_point}，等待 {step.wait_after}s...")
            if step.wait_after > 0:
                time.sleep(step.wait_after)

    print("\n全部素材初始化完成。")


# =============================================================================
# 用户配置区：已填入你量好的 1600x900 庭院（卷轴展开）全部 22 个素材区域
# =============================================================================

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "src" / "onmyoji" / "assets"
DEFAULT_PREVIEW_DIR = Path(__file__).resolve().parent / "_preview"
DEFAULT_PICK_ROOT = Path(__file__).resolve().parent / "_picked"

# 1. 测量坐标时的 MuMu 分辨率 (宽, 高)
BASE_RESOLUTION: Optional[tuple[int, int]] = (1600, 900)

# 2. 庭院（卷轴展开）全部 22 个不规则按钮区域
SCROLL_EXPANDED_AREA = PolygonRegion(
    points=((1506, 743), (1514, 877), (1515, 892), (1553, 885), (1549, 855), (1546, 754), (1547, 747))
)
BTN_SHIKIGAMI_RECORDS_AREA = PolygonRegion(
    points=((1365, 767), (1369, 791), (1372, 805), (1384, 815), (1398, 821), (1407, 818), (1404, 832), (1431, 829), (1447, 813), (1454, 793), (1453, 783), (1450, 773), (1438, 771), (1423, 767), (1418, 766), (1401, 766), (1429, 762), (1427, 762), (1421, 762), (1418, 762), (1433, 762), (1437, 762), (1422, 762), (1415, 760), (1412, 758), (1412, 755), (1411, 755))
)
BTN_ONMYOJI_AREA = PolygonRegion(
    points=((1233, 777), (1248, 793), (1239, 801), (1228, 805), (1226, 809), (1227, 812), (1256, 816), (1262, 821), (1265, 822), (1273, 827), (1277, 824), (1293, 807), (1297, 796), (1306, 781), (1315, 771), (1318, 766), (1318, 763), (1314, 761), (1305, 757), (1301, 755), (1293, 754), (1287, 754), (1283, 752), (1279, 752), (1275, 750), (1287, 749), (1293, 749), (1301, 749), (1304, 749), (1311, 754), (1309, 770), (1281, 747), (1288, 747), (1295, 746), (1299, 747))
)
BTN_FRIENDS_AREA = PolygonRegion(
    points=((1083, 776), (1100, 824), (1104, 841), (1139, 846), (1163, 838), (1175, 840), (1169, 812), (1163, 784), (1161, 766))
)
BTN_TALISMAN_PASS_AREA = PolygonRegion(
    points=((953, 766), (958, 832), (1021, 831), (1034, 821), (1033, 782), (1030, 761), (1029, 756), (1020, 770), (1020, 763))
)
BTN_SHOP_AREA = PolygonRegion(
    points=((829, 778), (807, 790), (808, 802), (808, 816), (822, 825), (821, 832), (848, 835), (864, 835), (875, 827), (882, 815), (883, 805), (878, 796), (872, 780), (854, 773), (835, 762))
)
BTN_GUILD_AREA = PolygonRegion(
    points=((667, 760), (686, 790), (675, 821), (744, 824), (745, 785), (744, 774), (711, 762), (674, 760), (675, 763))
)
BTN_TEAM_AREA = PolygonRegion(
    points=((561, 762), (547, 773), (539, 786), (544, 803), (543, 825), (577, 829), (584, 829), (604, 807), (603, 788))
)
BTN_WAREHOUSE_AREA = PolygonRegion(
    points=((404, 764), (387, 786), (397, 795), (386, 810), (391, 828), (399, 837), (464, 835), (475, 827), (462, 779))
)
BTN_TRAVEL_INN_AREA = PolygonRegion(
    points=((248, 769), (264, 822), (313, 824), (313, 772), (313, 757))
)
BTN_COLLECTION_AREA = PolygonRegion(
    points=((116, 765), (121, 802), (190, 801), (184, 762), (160, 759))
)
BTN_EVOKE_AREA = PolygonRegion(
    points=((1227, 274), (1234, 325), (1285, 322), (1269, 272))
)
BTN_EXPLORE_AREA = PolygonRegion(
    points=((911, 294), (909, 342), (946, 345), (949, 292), (932, 282))
)
BTN_DAILY_TASKS_AREA = PolygonRegion(
    points=((602, 566), (593, 595), (608, 602), (628, 598), (629, 582), (623, 567))
)
BTN_WANTED_QUESTS_AREA = PolygonRegion(
    points=((285, 379), (266, 413), (283, 431), (295, 440), (318, 429), (325, 399), (316, 376))
)
BTN_JIZO_STATUE_AREA = PolygonRegion(
    points=((94, 417), (88, 448), (112, 462), (131, 466), (136, 445), (136, 417), (120, 412))
)
BTN_TOWN_AREA = PolygonRegion(
    points=((1248, 426), (1252, 490), (1309, 478), (1308, 423), (1299, 416))
)
BTN_ACTIVITY_DRAWER_AREA = PolygonRegion(
    points=((1546, 125), (1557, 153), (1519, 150), (1522, 163), (1541, 171), (1555, 176), (1562, 179), (1575, 200), (1579, 207), (1588, 222), (1592, 215), (1591, 166), (1587, 135), (1590, 114), (1576, 110))
)
BTN_DAILY_GIFT_AREA = PolygonRegion(
    points=((521, 620), (505, 644), (541, 652), (556, 634))
)
BTN_MAIL_AREA = PolygonRegion(
    points=((1419, 30), (1426, 65), (1470, 58), (1463, 22), (1470, 19))
)
BTN_SAKURA_MENU_AREA = PolygonRegion(
    points=((1349, 22), (1334, 38), (1346, 61), (1370, 65), (1381, 41), (1383, 27), (1370, 22))
)
BTN_CHAT_AREA = PolygonRegion(
    points=((1510, 23), (1503, 42), (1513, 54), (1529, 62), (1544, 59), (1551, 40), (1548, 23), (1544, 15), (1532, 14), (1524, 12))
)
BTN_RETURN_AREA = Region(x1=16, y1=10, x2=96, y2=86)

# 3. 按界面跳转顺序填写采集步骤（从展开卷轴的庭院出发，依次访问召唤屋、探索地图、式神录）
CAPTURE_STEPS: tuple[CaptureStep, ...] = (
    CaptureStep(
        name="courtyard_expanded",
        save_full_as="courtyard_expanded.png",
        crops=(
            CropSpec("scroll_expanded.png", SCROLL_EXPANDED_AREA),
            CropSpec("button_shikigami_records.png", BTN_SHIKIGAMI_RECORDS_AREA),
            CropSpec("button_onmyoji.png", BTN_ONMYOJI_AREA),
            CropSpec("button_friends.png", BTN_FRIENDS_AREA),
            CropSpec("button_talisman_pass.png", BTN_TALISMAN_PASS_AREA),
            CropSpec("button_shop.png", BTN_SHOP_AREA),
            CropSpec("button_guild.png", BTN_GUILD_AREA),
            CropSpec("button_team.png", BTN_TEAM_AREA),
            CropSpec("button_warehouse.png", BTN_WAREHOUSE_AREA),
            CropSpec("button_travel_inn.png", BTN_TRAVEL_INN_AREA),
            CropSpec("button_collection.png", BTN_COLLECTION_AREA),
            CropSpec("button_evoke.png", BTN_EVOKE_AREA),
            CropSpec("button_explore.png", BTN_EXPLORE_AREA),
            CropSpec("button_daily_tasks.png", BTN_DAILY_TASKS_AREA),
            CropSpec("button_wanted_quests.png", BTN_WANTED_QUESTS_AREA),
            CropSpec("button_jizo_statue.png", BTN_JIZO_STATUE_AREA),
            CropSpec("button_town.png", BTN_TOWN_AREA),
            CropSpec("button_activity_drawer.png", BTN_ACTIVITY_DRAWER_AREA),
            CropSpec("button_daily_gift.png", BTN_DAILY_GIFT_AREA),
            CropSpec("button_mail.png", BTN_MAIL_AREA),
            CropSpec("button_sakura_menu.png", BTN_SAKURA_MENU_AREA),
            CropSpec("button_chat.png", BTN_CHAT_AREA),
        ),
        next_tap=BTN_EVOKE_AREA,
        wait_after=2.5,
    ),
    CaptureStep(
        name="evoke_room",
        save_full_as="evoke_room.png",
        crops=(
            CropSpec("label_evoke.png", PolygonRegion(points=((210, 16), (211, 63), (289, 58), (294, 21)))),
            CropSpec("button_shrine.png", PolygonRegion(points=((1356, 388), (1349, 534), (1499, 555), (1509, 389), (1502, 372)))),
            CropSpec("button_memory_scroll.png", PolygonRegion(points=((1460, 176), (1480, 280), (1510, 280), (1496, 167)))),
            CropSpec("store_evoke.png", PolygonRegion(points=((1505, 779), (1510, 880), (1572, 870), (1571, 791)))),
        ),
        next_tap=BTN_RETURN_AREA,
        wait_after=2.5,
    ),
    CaptureStep(
        name="courtyard_to_exploration",
        next_tap=BTN_EXPLORE_AREA,
        wait_after=2.5,
    ),
    CaptureStep(
        name="exploration_map",
        save_full_as="exploration_map.png",
        crops=(
            CropSpec("button_evo_materials.png", PolygonRegion(points=((78, 824), (101, 856), (71, 860), (80, 883), (157, 876), (156, 861), (142, 850), (157, 830), (148, 810), (130, 795), (107, 795), (95, 795), (82, 801)))),
            CropSpec("button_soul_zone.png", PolygonRegion(points=((200, 822), (212, 854), (209, 875), (253, 881), (254, 856), (268, 842), (257, 818), (256, 807), (240, 797), (228, 797), (214, 797), (265, 802), (215, 797), (204, 816)))),
            CropSpec("button_realm_raid.png", PolygonRegion(points=((317, 801), (332, 854), (310, 860), (311, 879), (370, 881), (393, 876), (392, 860), (381, 837), (388, 821), (373, 796), (381, 795)))),
            CropSpec("button_totem_zone.png", PolygonRegion(points=((439, 815), (445, 853), (451, 861), (447, 869), (455, 877), (486, 874), (490, 859), (497, 844), (498, 827), (497, 814), (493, 801), (488, 800), (478, 797), (471, 795), (467, 795), (458, 795), (453, 796), (445, 797)))),
            CropSpec("button_shikigami_dispatch.png", PolygonRegion(points=((553, 802), (566, 847), (564, 857), (551, 862), (546, 878), (577, 879), (619, 882), (625, 876), (632, 868), (609, 846), (625, 829), (624, 819), (610, 803), (609, 793), (586, 792)))),
            CropSpec("button_secret_zone.png", PolygonRegion(points=((683, 802), (690, 841), (691, 854), (671, 866), (670, 878), (702, 878), (732, 877), (744, 875), (752, 870), (740, 848), (740, 829), (746, 810), (726, 801), (712, 796)))),
            CropSpec("button_demon_seal.png", PolygonRegion(points=((809, 799), (801, 839), (800, 853), (788, 859), (785, 869), (791, 877), (820, 879), (843, 877), (867, 875), (858, 832), (859, 808), (842, 792), (827, 792)))),
            CropSpec("button_hero_trial.png", PolygonRegion(points=((1046, 798), (1033, 834), (1046, 855), (1054, 862), (1080, 855), (1099, 840), (1094, 822), (1082, 811)))),
            CropSpec("button_six_realms.png", PolygonRegion(points=((1174, 789), (1150, 832), (1169, 842), (1188, 853), (1210, 840), (1223, 834), (1228, 820), (1233, 808)))),
            CropSpec("button_contract_realm.png", PolygonRegion(points=((1298, 796), (1282, 832), (1282, 848), (1312, 854), (1323, 854), (1333, 852), (1337, 833), (1335, 824), (1334, 809), (1340, 806)))),
            CropSpec("label_main_story.png", PolygonRegion(points=((1333, 213), (1332, 257), (1450, 252), (1446, 218)))),
        ),
        next_tap=BTN_RETURN_AREA,
        wait_after=2.5,
    ),
    CaptureStep(
        name="courtyard_to_shikigami_records",
        next_tap=BTN_SHIKIGAMI_RECORDS_AREA,
        wait_after=2.5,
    ),
    CaptureStep(
        name="shikigami_records",
        save_full_as="shikigami_records.png",
        crops=(
            CropSpec("label_shikigami_records.png", PolygonRegion(points=((125, 16), (123, 55), (253, 51), (251, 12), (244, 7)))),
            CropSpec("label_preset.png", PolygonRegion(points=((430, 106), (431, 143), (509, 144), (511, 105)))),
            CropSpec("button_shikigami_search.png", PolygonRegion(points=((343, 103), (341, 137), (387, 144), (394, 91)))),
            CropSpec("button_shikigami_filter.png", PolygonRegion(points=((549, 100), (556, 154), (596, 148), (594, 102), (600, 95)))),
            CropSpec("label_my_shikigami.png", PolygonRegion(points=((62, 101), (56, 140), (179, 139), (185, 102)))),
        ),
        next_tap=BTN_RETURN_AREA,
        wait_after=2.0,
    ),
)


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="基于 MuMu 模拟器的阴阳师素材自动初始化脚手架（支持不规则多边形裁剪与自动导出）"
    )
    parser.add_argument(
        "--serial",
        default=None,
        help="指定 ADB 设备序列号（如 127.0.0.1:16384），默认自动连接唯一设备",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help=f"素材保存目录（默认: {DEFAULT_OUTPUT_DIR}）",
    )
    parser.add_argument(
        "--pick",
        action="store_true",
        help="启动混合标注工具（按 1/2/3 切换 静态多边形 / 静态矩形 / OCR矩形），自动区分导出",
    )
    parser.add_argument(
        "--pick-rect",
        action="store_true",
        help="启动纯矩形静态框选工具",
    )
    parser.add_argument(
        "--pick-ocr",
        action="store_true",
        help="启动纯 OCR 矩形采集工具，逐行输出 OcrTemplate(roi=(Point(...), Point(...)))",
    )
    parser.add_argument(
        "--image",
        type=Path,
        default=None,
        help="配合 --pick / --pick-rect / --pick-ocr 使用，直接从本地截图文件采集（无需连接模拟器）",
    )
    parser.add_argument(
        "--no-ocr",
        action="store_true",
        help="配合 --pick / --pick-ocr 使用，跳过 OCR 参考文本识别",
    )
    parser.add_argument(
        "--scene",
        default=None,
        help="配合 --pick / --pick-rect / --pick-ocr 使用，指定当前界面名称（默认按时间戳命名）",
    )
    parser.add_argument(
        "--apply",
        type=Path,
        default=None,
        help="读取 regions.json，按其中的 filename 批量复制静态素材到 --output-dir 并更新 snippet.py",
    )
    parser.add_argument(
        "--auto-scale",
        action="store_true",
        help="当模拟器分辨率与 BASE_RESOLUTION 不同时，按比例自动换算坐标",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅打印执行计划，不连接模拟器也不写入任何文件",
    )
    parser.add_argument(
        "--save-preview",
        action="store_true",
        help=f"保存带绿色选区轮廓与红点标注的核对预览图到 {DEFAULT_PREVIEW_DIR}",
    )
    parser.add_argument(
        "--only",
        default=None,
        help="仅执行指定名称的单个步骤（如 --only courtyard_expanded）",
    )
    return parser.parse_args(argv)


def load_picker_screen(image_path: Optional[Path], serial: Optional[str]) -> np.ndarray:
    """从本地图片或实时模拟器截屏加载交互选区画面。"""
    if image_path is not None:
        screen = cv2.imread(str(image_path))
        if screen is None:
            raise FileNotFoundError(f"无法读取本地截图: {image_path}")
        return screen
    return MuMuClient(serial=serial).capture_bgr()


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    if args.apply is not None:
        apply_manifest(args.apply, args.output_dir)
        return 0

    if args.pick or args.pick_rect or args.pick_ocr:
        default_name = (
            args.image.stem
            if args.image is not None
            else datetime.now().strftime("scene_%Y%m%d_%H%M%S")
        )
        scene_name = args.scene or default_name
        pick_dir = DEFAULT_PICK_ROOT / scene_name
        screen = load_picker_screen(args.image, args.serial)
        if args.pick:
            run_mixed_picker(screen, scene_name, pick_dir, use_ocr=not args.no_ocr)
        elif args.pick_rect:
            run_rect_picker(screen, scene_name, pick_dir)
        else:
            run_ocr_picker(screen, scene_name, pick_dir, use_ocr=not args.no_ocr)
        return 0

    run_pipeline(
        steps=CAPTURE_STEPS,
        output_dir=args.output_dir,
        base_resolution=BASE_RESOLUTION,
        serial=args.serial,
        auto_scale=args.auto_scale,
        dry_run=args.dry_run,
        save_preview=args.save_preview,
        preview_dir=DEFAULT_PREVIEW_DIR,
        only_step=args.only,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
