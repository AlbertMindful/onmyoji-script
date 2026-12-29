import random
from typing import Callable, Optional, Sequence
import cv2
from onmyoji.capturer import Capturer
from onmyoji.controller import Controller
from onmyoji.image import find_image
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point, Size
from onmyoji.exceptions import *
from onmyoji.ocr_engine import ocr, OcrTarget
import time
import onmyoji.graph as graph
from onmyoji.mapping import *
from onmyoji.logger import get_logger
import numpy as np

logger = get_logger(__name__)

_OVERLAY_PRIORITY_SCENES: tuple[Scene, ...] = (
    Scene.MAIL,
    Scene.WANTED_QUESTS_DETAIL,
    Scene.SHIKIGAMI_PRESET,
    Scene.SOUL_ZONE_DETAIL,
    Scene.AWAKENING_ZONE_DETAIL,
    Scene.SECRET_ZONE_DETAIL,
)

_RECONNECT_OCR_KEYWORDS: tuple[str, ...] = ("正在连接", "重新连接", "连接中")


class Bot:
    def __init__(
        self,
        capturer: Capturer,
        controller: Controller,
        *,
        sleep_fn: Optional[Callable[[float], None]] = None,
        time_fn: Optional[Callable[[], float]] = None,
        reconnect_timeout: float = 60.0,
        reconnect_poll_interval: float = 0.6,
        reconnect_settle_delay: float = 0.35,
        reconnect_threshold: float = 0.78,
        on_reconnecting: Optional[Callable[[bool, float], None]] = None,
    ) -> None:
        self.capturer = capturer
        self.controller = controller
        self._last_scene: Scene = Scene.UNKNOWN
        self._sleep = sleep_fn if sleep_fn is not None else (lambda s: time.sleep(s))
        self._now = time_fn if time_fn is not None else (lambda: time.monotonic())
        self._rng = random.Random()
        self.reconnect_timeout = reconnect_timeout
        self.reconnect_poll_interval = reconnect_poll_interval
        self.reconnect_settle_delay = reconnect_settle_delay
        self.reconnect_threshold = reconnect_threshold
        self._on_reconnecting = on_reconnecting

    def set_reconnect_hooks(
        self,
        *,
        sleep_fn: Optional[Callable[[float], None]] = None,
        on_reconnecting: Optional[Callable[[bool, float], None]] = None,
    ) -> None:
        """注入协作式休眠与重连状态回调（供 TUI 实时提示与响应暂停/停止）。"""
        if sleep_fn is not None:
            self._sleep = sleep_fn
        if on_reconnecting is not None:
            self._on_reconnecting = on_reconnecting

    def is_reconnecting(self, screen: Optional[np.ndarray] = None) -> bool:
        """检测画面中央是否出现「正在连接......」网络重连遮罩（亚毫秒级模板预筛 + 边界 OCR 兜底）。"""
        frame = self.capturer.capture() if screen is None else screen
        if not isinstance(frame, np.ndarray) or frame.size == 0:
            return False

        tmpl = TEMPLATES.get(SceneElement.LABEL_RECONNECTING)
        if not isinstance(tmpl, Template) or not tmpl.path.exists():
            return False

        roi = tmpl.roi
        if roi is not None:
            p1, p2 = roi
            if frame.shape[0] < p2.y or frame.shape[1] < p2.x:
                return False
            patch = frame[p1.y : p2.y, p1.x : p2.x]
        else:
            patch = frame

        t_img = tmpl.image
        if patch.shape[0] < t_img.shape[0] or patch.shape[1] < t_img.shape[1]:
            return False

        res = cv2.matchTemplate(patch, t_img, cv2.TM_CCOEFF_NORMED)
        score = float(res.max())
        if score >= self.reconnect_threshold:
            return True

        # 仅在分数处于边界区间时启用一次 OCR 复核，正常帧 (<0.45) 零 OCR 开销
        if score >= 0.62:
            ocr_res = ocr.recognize(patch)
            if ocr_res:
                joined = "".join(item.text for item in ocr_res)
                if any(kw in joined for kw in _RECONNECT_OCR_KEYWORDS):
                    return True
        return False

    def wait_for_reconnect(
        self,
        screen: Optional[np.ndarray] = None,
        *,
        timeout: Optional[float] = None,
        poll_interval: Optional[float] = None,
    ) -> tuple[bool, np.ndarray]:
        """若当前处于「正在连接......」状态，则暂停操作直至恢复，返回 `(是否等待过, 恢复后的最新画面)`。"""
        frame = self.capturer.capture() if screen is None else screen
        if not self.is_reconnecting(frame):
            return False, frame

        max_wait = self.reconnect_timeout if timeout is None else max(0.0, float(timeout))
        interval = (
            self.reconnect_poll_interval
            if poll_interval is None
            else max(0.05, float(poll_interval))
        )
        t0 = self._now()
        logger.warning("检测到网络波动「正在连接......」，暂停点击并等待恢复...")
        if self._on_reconnecting is not None:
            try:
                self._on_reconnecting(True, 0.0)
            except Exception:
                pass

        recovered = False
        try:
            while self._now() - t0 < max_wait:
                self._sleep(interval)
                frame = self.capturer.capture()
                if not self.is_reconnecting(frame):
                    recovered = True
                    break
        finally:
            waited = max(0.0, self._now() - t0)
            if recovered and self.reconnect_settle_delay > 0:
                self._sleep(self.reconnect_settle_delay)
                frame = self.capturer.capture()
            if self._on_reconnecting is not None:
                try:
                    self._on_reconnecting(False, waited)
                except Exception:
                    pass

        if recovered:
            logger.info("网络连接已恢复（等待 %.1fs），继续执行", waited)
        else:
            logger.warning("等待「正在连接......」恢复超时（%.1fs），尝试继续", waited)
        return True, frame

    def _click_text_on_current_screen(
            self,
            text: str,
            element: SceneElement,
            is_precise: bool = True,
            *,
            screen: Optional[np.ndarray] = None,
    ) -> Optional[Point]:
        template = TEMPLATES[element]
        if isinstance(template, OcrTemplate):
            frame = self.capturer.capture() if screen is None else screen
            target = OcrTarget(text, template.roi, is_precise)
            find_box = getattr(ocr, "find_text_box", None)
            if callable(find_box):
                matched = find_box(target, frame)
                if matched is None:
                    return None
                center, box_size = matched
                return self.controller.click(center, box_size)
            center = ocr.find_text(target, frame)
            if center is None:
                return None
            return self.controller.click(center, Size(height=20, width=40))

        return None

    def _click_template(
            self,
            template: np.ndarray,
            *,
            screen: Optional[np.ndarray] = None,
            roi: Optional[tuple[Point, Point]] = None,
    ) -> Optional[Point]:
        """返回点击的位置，失败返回None"""
        screenshot = self.capturer.capture() if screen is None else screen
        h, w = template.shape[0:2]
        size = Size(height=h, width=w)

        center = find_image(screenshot, template, roi=roi)
        if not center:
            logger.debug("Template not matched on current screen.")
            return None

        return self.controller.click(center, size)

    def click_scene_element(
            self,
            element: SceneElement,
            text: Optional[str] = None,
            is_precise: bool = True,
            *,
            screen: Optional[np.ndarray] = None,
    ) -> Point:
        """返回点击的位置，失败抛出TemplateNotExistedError"""
        if screen is not None:
            waited, recovered_screen = self.wait_for_reconnect(screen)
            if waited:
                screen = recovered_screen
        else:
            _, screen = self.wait_for_reconnect()

        if text is not None:
            center = self._click_text_on_current_screen(
                text, element, is_precise, screen=screen
            )
            if center is None:
                raise TemplateNotExistedError
            return center

        template = TEMPLATES[element]
        if isinstance(template, OcrTemplate):
            raise TemplateNotExistedError
        if isinstance(template, Sequence):
            frame = self.capturer.capture() if screen is None else screen
            for version in template:
                if isinstance(version, Template):
                    center = self._click_template(version.image, screen=frame, roi=version.roi)
                else:
                    center = self._click_template(version, screen=frame)
                if center:
                    return center
            raise TemplateNotExistedError

        center = self._click_template(template.image, screen=screen, roi=template.roi)
        if not center:
            raise TemplateNotExistedError
        return center

    def exists_scene_element(
            self, 
            element: SceneElement, 
            text: Optional[str] = None, 
            is_precise: bool = True,
            *,
            screen: Optional[np.ndarray] = None,
    ) -> bool:
        screen = self.capturer.capture() if screen is None else screen
        template = TEMPLATES[element]
        if isinstance(template, Sequence):
            for version in template:
                if isinstance(version, Template):
                    center = find_image(screen, version.image, roi=version.roi)
                else:
                    center = find_image(screen, version)
                if center:
                    return True
            return False
        elif isinstance(template, Template):
            center = find_image(screen, template.image, roi=template.roi)
            return center is not None
        else:
            center = ocr.find_text(OcrTarget(text, template.roi, is_precise), screen)
            return center is not None

    def _matches_all_traits(
            self, 
            all_traits: Sequence[SceneElement], 
            screen: np.ndarray
    ) -> bool:
        for trait in all_traits:
            template = TEMPLATES[trait]
            if isinstance(template, OcrTemplate):
                return False

            # 动态特征或多主题皮肤模板，匹配任意一个即可。
            if isinstance(template, Sequence):
                matched = False
                for version in template:
                    if isinstance(version, Template):
                        if find_image(screen, version.image, roi=version.roi) is not None:
                            matched = True
                            break
                    elif find_image(screen, version) is not None:
                        matched = True
                        break
                if not matched:
                    return False
            else:
                if find_image(screen, template.image, roi=template.roi) is None:
                    return False
        return True

    def _matches_scene(self, traits: Sequence, screen: np.ndarray) -> bool:
        if all(isinstance(x, list) for x in traits):
            return any(
                self._matches_all_traits(group, screen)
                for group in traits
            )
        return self._matches_all_traits(traits, screen)

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        """探查并返回当前所在Scene以及对应的画面（优先测试高优弹窗与上一帧场景，遇「正在连接」自动等待恢复）。"""
        captured: np.ndarray = self.capturer.capture()
        _, captured = self.wait_for_reconnect(captured)
        current: Scene = Scene.UNKNOWN
        checked: set[Scene] = set()

        last = self._last_scene
        if last in SCENE_TARGETS_MAP:
            for overlay in _OVERLAY_PRIORITY_SCENES:
                if overlay == last:
                    break
                if overlay in SCENE_TARGETS_MAP:
                    checked.add(overlay)
                    if self._matches_scene(SCENE_TARGETS_MAP[overlay], captured):
                        self._last_scene = overlay
                        return overlay, captured

            checked.add(last)
            if self._matches_scene(SCENE_TARGETS_MAP[last], captured):
                return last, captured

        for scene, traits in SCENE_TARGETS_MAP.items():
            if scene in checked:
                continue
            if self._matches_scene(traits, captured):
                current = scene
                break

        self._last_scene = current
        return current, captured

    def _sleep_jittered(self, base_seconds: float, low_ratio: float = 0.8, high_ratio: float = 1.3) -> None:
        if base_seconds <= 0:
            return
        self._sleep(self._rng.uniform(base_seconds * low_ratio, base_seconds * high_ratio))

    def dismiss_battle_defeat(
        self,
        *,
        max_taps: int = 5,
        interval: float = 0.45,
    ) -> Scene:
        """从战斗失败界面（含「是否再次挑战？」弹窗）点击安全区域退出并返回退出后的场景。"""
        curr_scene, screen = self.detect_current_scene()
        for _ in range(max(1, max_taps)):
            if curr_scene != Scene.BATTLE_DEFEAT:
                return curr_scene
            if self.exists_scene_element(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen=screen):
                logger.info("检测到战斗失败「是否再次挑战？」弹窗，点击「取消」")
                try:
                    self.click_scene_element(SceneElement.BTN_BATTLE_RETRY_CANCEL, screen=screen)
                except TemplateNotExistedError:
                    pass
            else:
                logger.info("检测到战斗失败界面，点击空白安全区退出")
                self.controller.click(Point(1440, 640), Size(140, 110))
            if interval > 0:
                self._sleep_jittered(interval)
            curr_scene, screen = self.detect_current_scene()
        return curr_scene

    # 未知场景兜底退出顺序：(SceneElement, threshold, 可选限定角区 ROI)
    # 1. 右上角 × 关闭弹窗（覆盖常规红底 ×、邮件 × 及寮办情报屋发光 ×）；
    # 2. 确认/取消弹窗；
    # 3. 左上角倒三角返回（阈值 0.72 兼顾常规与花合战等深色主题皮肤）
    _UNKNOWN_EXIT_RULES: tuple[
        tuple[SceneElement, float, Optional[tuple[Point, Point]]], ...
    ] = (
        (SceneElement.BTN_MAIL_CLOSE, 0.78, (Point(900, 0), Point(1600, 320))),
        (SceneElement.BTN_WANHUA_SKIP, 0.82, (Point(1350, 0), Point(1600, 160))),
        (SceneElement.BTN_WANHUA_CLOSE, 0.78, (Point(900, 0), Point(1600, 320))),
        (SceneElement.BTN_REALM_CLOSE, 0.78, (Point(900, 0), Point(1600, 320))),
        (SceneElement.BTN_BATTLE_RETRY_CANCEL, 0.82, None),
        (SceneElement.BTN_EXPLORE_EXIT_CONFIRM, 0.82, None),
        (SceneElement.BTN_RETURN, 0.72, (Point(0, 0), Point(220, 200))),
    )
    # 无 × / 无倒三角的全屏浮窗（如玩家个人主页名片、奖励弹窗）安全空白点击区
    # 避开庭院左上角玩家头像 (0..160, 0..170)、顶部资源栏及底部导航栏 (y > 740)
    _UNKNOWN_BLANK_DISMISS_ZONES: tuple[tuple[Point, Size], ...] = (
        (Point(355, 86), Size(28, 60)),
        (Point(36, 460), Size(60, 24)),
    )

    def _find_unknown_exit_button(
        self, screen: np.ndarray
    ) -> Optional[tuple[SceneElement, Point, Size]]:
        """在未知场景截图中按角区 ROI 查找右上角 × / 弹窗按钮 / 左上角倒三角返回按钮。"""
        if screen is None or getattr(screen, "ndim", 0) < 2:
            return None
        for elem, threshold, roi in self._UNKNOWN_EXIT_RULES:
            tmpl = TEMPLATES.get(elem)
            if not isinstance(tmpl, Template):
                continue
            try:
                tmpl_img = tmpl.image
            except Exception:
                continue
            effective_roi = roi if roi is not None else tmpl.roi
            center = find_image(screen, tmpl_img, threshold=threshold, roi=effective_roi)
            if center is not None:
                return elem, center, tmpl.size
        return None

    def recover_from_unknown_scene(
        self,
        *,
        max_steps: int = 4,
        step_delay: float = 0.50,
    ) -> Scene:
        """当前处于 UNKNOWN 场景时，依次尝试点击右上角 × / 左上角倒三角 / 空白区返回已知场景。"""
        curr_scene, screen = self.detect_current_scene()
        if curr_scene == Scene.BATTLE_DEFEAT:
            curr_scene = self.dismiss_battle_defeat()
        if curr_scene != Scene.UNKNOWN:
            return curr_scene

        for step in range(max(1, max_steps)):
            matched = self._find_unknown_exit_button(screen)
            if matched is not None:
                elem, center, area = matched
                logger.info(
                    "未知场景自动恢复 (%d/%d)：点击退出按钮 %s @ %s",
                    step + 1,
                    max_steps,
                    elem.name,
                    center,
                )
                self.controller.click(center, area)
            else:
                zone_center, zone_size = self._UNKNOWN_BLANK_DISMISS_ZONES[
                    step % len(self._UNKNOWN_BLANK_DISMISS_ZONES)
                ]
                logger.info(
                    "未知场景自动恢复 (%d/%d)：未发现 ×/返回按钮，点击空白区 %s 尝试关闭浮窗",
                    step + 1,
                    max_steps,
                    zone_center,
                )
                self.controller.click(zone_center, zone_size)

            if step_delay > 0:
                self._sleep_jittered(step_delay)

            curr_scene, screen = self.detect_current_scene()
            if curr_scene == Scene.BATTLE_DEFEAT:
                curr_scene = self.dismiss_battle_defeat()
                if curr_scene == Scene.UNKNOWN:
                    curr_scene, screen = self.detect_current_scene()
            if curr_scene != Scene.UNKNOWN:
                logger.info("未知场景已成功恢复至 %s", curr_scene.name)
                return curr_scene

        logger.warning("未知场景自动恢复 %d 步后仍为 UNKNOWN", max_steps)
        return curr_scene

    def navigate_to(self, target: Scene) -> None:
            """导航到target, 未能到达则抛出TargetNotNavigatedError"""
            curr_scene, curr_screen = self.detect_current_scene()
            if curr_scene == Scene.BATTLE_DEFEAT:
                curr_scene = self.dismiss_battle_defeat()
                wait_deadline = self._now() + 5.0
                while curr_scene == Scene.UNKNOWN and self._now() < wait_deadline:
                    self._sleep(0.10)
                    curr_scene, curr_screen = self.detect_current_scene()
                if curr_scene != Scene.UNKNOWN:
                    curr_scene, curr_screen = self.detect_current_scene()
            elif curr_scene == Scene.MAIL and target != Scene.MAIL:
                logger.info("当前位于邮箱弹窗，先关闭邮箱再导航至 %s", target.name)
                try:
                    self.click_scene_element(SceneElement.BTN_MAIL_CLOSE, screen=curr_screen)
                    self._sleep(self._rng.uniform(0.35, 0.55))
                    curr_scene, curr_screen = self.detect_current_scene()
                except TemplateNotExistedError:
                    pass
            if curr_scene == Scene.UNKNOWN:
                curr_scene = self.recover_from_unknown_scene()
                curr_screen = None
            logger.info("Navigating from %s to %s", curr_scene.name, target.name)
             
            if curr_scene == target:
                logger.info("Already at target scene: %s", target.name)
                return

            path = self._route_path(curr_scene, target)
            
            # 超出初始预期步数5步就不再尝试，抛出异常NavigateError
            limit = len(path) + 4
            while limit != 0 and curr_scene != target:
                try:
                    next_page = path[1]
                    reached_scene, curr_screen = self._goto_next_scene(
                        next_page,
                        current_scene=curr_scene if curr_screen is not None else None,
                        screenshot=curr_screen,
                        remaining_path=tuple(path[1:]),
                    )
                    curr_scene = reached_scene
                    if curr_scene == target:
                        return
                    if curr_scene in path:
                        idx = path.index(curr_scene)
                        path = path[idx:]
                    else:
                        path = self._route_path(curr_scene, target)
                except TargetNotNavigatedError:
                    # 跳转失败，检查当前在哪里，然后重新规划路线
                    curr_scene, curr_screen = self.detect_current_scene()
                    if curr_scene == Scene.UNKNOWN:
                        curr_scene = self.recover_from_unknown_scene()
                        curr_screen = None
                    if curr_scene == target:
                        return
                    path = self._route_path(curr_scene, target)

                limit -= 1

            if curr_scene != target:
                raise TargetNotNavigatedError
        
    def _route_path(self, start: Scene, target: Scene) -> list[Scene]:
        """规划路线，规划失败抛出TargetNotNavigatedError"""
        path = graph.find_shortest_path(SCENE_GRAPH, start, target)
        logger.debug(
            "Route planned %s -> %s: %s",
            start.name,
            target.name,
            [s.name for s in path] if path else None,
        )
        if not path:
            raise TargetNotNavigatedError
        return path

    def _wait_for_navigation_step(
        self,
        target: Scene,
        *,
        start_scene: Scene,
        acceptable_ahead: Sequence[Scene] = (),
        timeout: float = 6.5,
        interval: float = 0.10,
        dismiss_unknown_after: Optional[float] = None,
        dismiss_unknown_interval: float = 2.0,
    ) -> tuple[Scene, np.ndarray]:
        """等待单步导航完成；若直接跳到路径更靠后的节点（如御魂详情直返探索地图），立即接续免白等超时。"""
        ahead_set = set(acceptable_ahead)
        ahead_set.add(target)
        deadline = self._now() + timeout
        unexpected_scene: Optional[Scene] = None
        unexpected_streak = 0
        unknown_since: Optional[float] = None
        last_dismiss_at: Optional[float] = None
        dismiss_step = 0
        while self._now() < deadline:
            t_check = self._now()
            curr_scene, frame = self.detect_current_scene()
            if curr_scene in ahead_set:
                return curr_scene, frame
            if curr_scene == Scene.UNKNOWN:
                if unknown_since is None:
                    unknown_since = self._now()
                elif (
                    dismiss_unknown_after is not None
                    and self._now() - unknown_since >= dismiss_unknown_after
                    and (
                        last_dismiss_at is None
                        or self._now() - last_dismiss_at >= dismiss_unknown_interval
                    )
                ):
                    last_dismiss_at = self._now()
                    matched = self._find_unknown_exit_button(frame)
                    if matched is not None:
                        elem, center, area = matched
                        logger.info(
                            "导航过渡中检测到未知弹窗/按钮 %s，自动点击关闭",
                            elem.name,
                        )
                        self.controller.click(center, area)
                    else:
                        zone_center, zone_size = self._UNKNOWN_BLANK_DISMISS_ZONES[
                            dismiss_step % len(self._UNKNOWN_BLANK_DISMISS_ZONES)
                        ]
                        dismiss_step += 1
                        logger.info(
                            "导航过渡中长时间停留在未知画面，点击空白区 %s 尝试跳过/关闭弹窗",
                            zone_center,
                        )
                        self.controller.click(zone_center, zone_size)
            else:
                unknown_since = None
            if curr_scene not in (start_scene, Scene.UNKNOWN):
                if curr_scene == unexpected_scene:
                    unexpected_streak += 1
                else:
                    unexpected_scene = curr_scene
                    unexpected_streak = 1
                if unexpected_streak >= 2:
                    return curr_scene, frame
            else:
                unexpected_scene = None
                unexpected_streak = 0
            elapsed_check = self._now() - t_check
            if elapsed_check > max(interval * 3.0, 1.0):
                deadline += elapsed_check
            self._sleep(interval)
        raise TimeoutError

    def _goto_next_scene(
        self,
        target: Scene,
        *,
        current_scene: Optional[Scene] = None,
        screenshot: Optional[np.ndarray] = None,
        remaining_path: Sequence[Scene] = (),
    ) -> tuple[Scene, Optional[np.ndarray]]:
        """跳转到相邻的scene，返回实际到达的场景与最新帧。

        Raises:
            TargetNotNavigatedError: 未能跳转到neighbor则抛出
        """
        if current_scene is not None and screenshot is not None:
            curr_scene = current_scene
        else:
            curr_scene, screenshot = self.detect_current_scene()
        if target == curr_scene:
            return curr_scene, screenshot

        if target not in SCENE_GRAPH.neighbors(curr_scene):
            raise TargetNotNavigatedError

        to_click = SCENE_GRAPH[curr_scene, target]

        try:
            # 庭院底部卷轴目标：先确保卷轴展开（或目标按钮已直接可见），并复用展开后的最新帧
            if curr_scene == Scene.COURTYARD and to_click in SCENE_ON_SCROLL:
                screenshot = self._expand_courtyard(screenshot, target_element=to_click)
            if (
                curr_scene == Scene.EXPLORATION_STAGE
                and target == Scene.EXPLORATION_MAP
            ):
                confirm_tmpl = TEMPLATES.get(SceneElement.BTN_EXPLORE_EXIT_CONFIRM)
                popup_open = (
                    isinstance(confirm_tmpl, Template)
                    and confirm_tmpl.path.exists()
                    and find_image(screenshot, confirm_tmpl.image, roi=confirm_tmpl.roi) is not None
                )
                if not popup_open:
                    self.click_scene_element(to_click, screen=screenshot)
                # 点击返回后会弹出「确认退出探索吗？」，需再点「确认」
                deadline = self._now() + 3.0
                while self._now() < deadline:
                    cur, cur_screen = self.detect_current_scene()
                    if cur == target:
                        return cur, cur_screen
                    if (
                        isinstance(confirm_tmpl, Template)
                        and confirm_tmpl.path.exists()
                        and find_image(cur_screen, confirm_tmpl.image, roi=confirm_tmpl.roi) is not None
                    ):
                        logger.info("检测到退出探索确认弹窗，点击「确认」")
                        if not popup_open:
                            self._sleep(self._rng.uniform(0.35, 0.55))
                        self.click_scene_element(SceneElement.BTN_EXPLORE_EXIT_CONFIRM, screen=cur_screen)
                        break
                    self._sleep(0.10)
                return self._wait_for_navigation_step(
                    target,
                    start_scene=curr_scene,
                    acceptable_ahead=remaining_path,
                )

            self.click_scene_element(to_click, screen=screenshot)
            if curr_scene == Scene.TITLE_SCREEN and target == Scene.COURTYARD:
                return self._wait_for_navigation_step(
                    target,
                    start_scene=curr_scene,
                    acceptable_ahead=remaining_path,
                    timeout=20.0,
                    dismiss_unknown_after=4.0,
                    dismiss_unknown_interval=2.0,
                )
            return self._wait_for_navigation_step(
                target,
                start_scene=curr_scene,
                acceptable_ahead=remaining_path,
            )
        except Exception:
            raise TargetNotNavigatedError

    def _expand_courtyard(
        self,
        screenshot: np.ndarray,
        target_element: Optional[SceneElement] = None,
        *,
        retries: int = 3,
        wait_timeout: float = 2.5,
        interval: float = 0.10,
    ) -> np.ndarray:
        """展开庭院底部卷轴（支持重试点击并在目标入口已可见时直接放行），返回展开后的最新帧。"""

        def _is_expanded(frame: np.ndarray) -> bool:
            if self.exists_scene_element(SceneElement.SCROLL_EXPANDED, screen=frame):
                return True
            if target_element is not None and self.exists_scene_element(
                target_element, screen=frame
            ):
                return True
            return False

        if _is_expanded(screenshot):
            return screenshot

        attempts = max(1, int(retries))
        cur_screen = screenshot
        for attempt in range(attempts):
            if attempt > 0:
                cur_screen = self.capturer.capture()
                if _is_expanded(cur_screen):
                    return cur_screen
            try:
                self.click_scene_element(SceneElement.SCROLL_COLLAPSED, screen=cur_screen)
            except TemplateNotExistedError:
                latest = self.capturer.capture()
                if _is_expanded(latest):
                    return latest

            deadline = self._now() + wait_timeout
            while self._now() < deadline:
                frame = self.capturer.capture()
                if _is_expanded(frame):
                    self._sleep(self._rng.uniform(0.35, 0.55))
                    return frame
                self._sleep(interval)

            if attempt + 1 < attempts:
                logger.warning(
                    "庭院卷轴未展开，重试点击卷轴 (%d/%d)",
                    attempt + 1,
                    attempts,
                )

        raise TargetNotNavigatedError("failed to expand courtyard scroll.")

    def wait_for_scene(
        self, 
        target: Scene, 
        timeout: float = 10.0,
        interval: float = 0.15,
    ):
        """等待某个template出现,等待超时抛出TimeoutError
        
        Args:
            target: 等待的图像
            timeout: 超时时间
            interval: 检查间隔(second)

        Raises:
            TimeoutError: 等待超时抛出
        """
        deadline = self._now() + timeout
        while self._now() < deadline:
            t_check = self._now()
            curr_scene, _ = self.detect_current_scene()
            if curr_scene == target:
                return
            # 若 detect_current_scene 内部等待了网络重连，顺延本次场景等待截止时间
            elapsed_check = self._now() - t_check
            if elapsed_check > max(interval * 3.0, 1.0):
                deadline += elapsed_check
            self._sleep(interval)

        raise TimeoutError

    def _wait_for_scene_element_with_size(
        self,
        target: SceneElement,
        timeout: float = 10.0,
        interval: float = 0.15,
    ) -> tuple[Point, Size]:
        deadline = self._now() + timeout
        while self._now() < deadline:
            t_check = self._now()
            screen = self.capturer.capture()
            waited, screen = self.wait_for_reconnect(screen)
            if waited:
                deadline += self._now() - t_check
            template = TEMPLATES[target]
            # OcrTemplate不支持waitfor
            if isinstance(template, OcrTemplate):
                raise TimeoutError

            if isinstance(template, Sequence):
                for version in template:
                    if isinstance(version, Template):
                        center = find_image(screen, version.image, roi=version.roi)
                        if center:
                            h, w = version.image.shape[0:2]
                            return center, Size(height=h, width=w)
                    else:
                        center = find_image(screen, version)
                        if center:
                            h, w = version.shape[0:2]
                            return center, Size(height=h, width=w)
            else:
                center = find_image(screen, template.image, roi=template.roi)
                if center:
                    h, w = template.image.shape[0:2]
                    return center, Size(height=h, width=w)

            self._sleep(interval)

        raise TimeoutError

    def wait_for_scene_element(
        self, 
        target: SceneElement, 
        timeout: float = 10.0,
        interval: float = 0.15,
    ) -> Point:
        """等待template出现在屏幕上，等待超时抛出TimeoutError,成功返回中心点

        Args:
            target: 被等待的template
            timeout: 超时时间
            interval: 检查间隔
        Raises:
            TimeoutError: 超时抛出
        """
        center, _ = self._wait_for_scene_element_with_size(target, timeout, interval)
        return center

    def wait_and_click_scene_element(
        self,
        element: SceneElement,
        timeout: float = 10.0,
        interval: float = 0.15,
    ) -> Point:
        """等待元素出现后直接点击已匹配到的坐标，避免二次截屏与重复匹配。"""
        center, size = self._wait_for_scene_element_with_size(element, timeout, interval)
        return self.controller.click(center, size)

    def get_current_text_on_scene_element(
            self, 
            element: SceneElement,
            *,
            screen: Optional[np.ndarray] = None,
    ) -> Optional[str]:
        screen = self.capturer.capture() if screen is None else screen
        template = TEMPLATES[element]
        if not isinstance(template, OcrTemplate):
            return None
        clip = screen[template.roi[0].y: template.roi[1].y, 
                      template.roi[0].x: template.roi[1].x]
        result = ocr.recognize(clip)
        if not result:
            return None
        if len(result) == 1:
            text = result[0].text.strip()
            return text or None

        def _bbox(item: object) -> Optional[tuple[float, float, float, float]]:
            box = getattr(item, "box", None)
            if not box:
                return None
            try:
                xs = [float(pt[0]) for pt in box]
                ys = [float(pt[1]) for pt in box]
                return min(xs), min(ys), max(xs), max(ys)
            except (TypeError, ValueError, IndexError):
                return None

        # 过滤 RapidOCR 偶发产出的重叠子框（例如同时检出 '4.1万' 与重叠的首字 '4'），保留面积/文本更完整的框
        entries = [(idx, item, _bbox(item)) for idx, item in enumerate(result)]
        kept: list[tuple[int, object, Optional[tuple[float, float, float, float]]]] = []
        for idx, item, rect in sorted(
            entries,
            key=lambda e: (
                0 if e[2] is None else -((e[2][2] - e[2][0]) * (e[2][3] - e[2][1])),
                -len(getattr(e[1], "text", "") or ""),
                e[0],
            ),
        ):
            if rect is not None:
                rx1, ry1, rx2, ry2 = rect
                rw = max(1e-6, rx2 - rx1)
                rh = max(1e-6, ry2 - ry1)
                is_dup = False
                for _, _, krect in kept:
                    if krect is None:
                        continue
                    kx1, ky1, kx2, ky2 = krect
                    inter_w = max(0.0, min(rx2, kx2) - max(rx1, kx1))
                    inter_h = max(0.0, min(ry2, ky2) - max(ry1, ky1))
                    if (inter_w / rw) >= 0.35 and (inter_h / rh) >= 0.50:
                        is_dup = True
                        break
                if is_dup:
                    continue
            kept.append((idx, item, rect))

        # 按垂直重叠 / 行中心距聚成逻辑行，行间自上而下、同行内严格按 x1 从左到右排序，
        # 避免固定像素分桶（如 round(y/20)）在边界处把同一行的框拆成两行导致左右倒序拼接
        lines: list[list[tuple[int, object, Optional[tuple[float, float, float, float]]]]] = []
        for entry in sorted(
            kept,
            key=lambda e: (
                0.0 if e[2] is None else (e[2][1] + e[2][3]) / 2.0,
                0.0 if e[2] is None else e[2][0],
                e[0],
            ),
        ):
            _, _, rect = entry
            if rect is None:
                lines.append([entry])
                continue
            ry1, ry2 = rect[1], rect[3]
            rh = max(1.0, ry2 - ry1)
            rcy = (ry1 + ry2) / 2.0
            placed = False
            for line in lines:
                ref_rect = line[0][2]
                if ref_rect is None:
                    continue
                ly1, ly2 = ref_rect[1], ref_rect[3]
                lh = max(1.0, ly2 - ly1)
                lcy = (ly1 + ly2) / 2.0
                v_overlap = max(0.0, min(ry2, ly2) - max(ry1, ly1))
                if (
                    v_overlap / min(rh, lh) >= 0.40
                    or abs(rcy - lcy) <= 0.60 * min(rh, lh)
                ):
                    line.append(entry)
                    placed = True
                    break
            if not placed:
                lines.append([entry])

        ordered: list[object] = []
        for line in lines:
            line.sort(key=lambda e: (0.0 if e[2] is None else e[2][0], e[0]))
            ordered.extend(item for _, item, _ in line)

        joined = "".join(item.text.strip() for item in ordered if getattr(item, "text", None))
        return joined or None
