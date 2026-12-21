from typing import Sequence, Optional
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

class Bot:
    def __init__(self, capturer: Capturer, controller: Controller) -> None:
        self.capturer = capturer
        self.controller = controller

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
            center = ocr.find_text(
                OcrTarget(
                    text, 
                    template.roi, 
                    is_precise
                    ),
                frame)
            if center is None:
                return None
            return self.controller.click(center, Size(*frame.shape[0:2]))

        return None


    def _click_template(
            self,
            template: np.ndarray,
            *,
            screen: Optional[np.ndarray] = None,
    ) -> Optional[Point]:
        """返回点击的位置，失败返回None"""
        screenshot = self.capturer.capture() if screen is None else screen
        size = Size(*template.shape[0:2])

        center  = find_image(screenshot, template)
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
                center = self._click_template(version, screen=frame)
                if center:
                    return center
            raise TemplateNotExistedError

        center = self._click_template(template.image, screen=screen)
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
                center = find_image(screen, version)
                if center:
                    return True
            return False
        elif isinstance(template, Template):
            center = find_image(screen, template.image)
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

            # 动态特征，有多个template，匹配任意一个即可。
            if isinstance(template, Sequence):
                if all(find_image(screen, version) is None for version in template):
                    return False
            else:
                if find_image(screen, template.image) is None:
                    return False
        return True

    def detect_current_scene(self) -> tuple[Scene, np.ndarray]:
        """探查并返回当前所在Scene以及对应的template"""
        captured: np.ndarray = self.capturer.capture()
        current: Scene = Scene.UNKNOWN

        for scene, traits in SCENE_TARGETS_MAP.items():
            # 一组特征集，满足任意一个特征集都可以
            if all(isinstance(x, list) for x in traits):
                matched = any(
                    self._matches_all_traits(group, captured)
                    for group in traits
                )
            else:
                matched = self._matches_all_traits(traits, captured)

            if matched:
                current = scene
                break

        return current, captured

    def dismiss_battle_defeat(
        self,
        *,
        max_taps: int = 5,
        interval: float = 0.25,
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
            time.sleep(interval)
            curr_scene, screen = self.detect_current_scene()
        return curr_scene

    def navigate_to(self, target: Scene) -> None:
            """导航到target, 未能到达则抛出TargetNotNavigatedError"""
            curr_scene, _ = self.detect_current_scene()
            if curr_scene == Scene.BATTLE_DEFEAT:
                curr_scene = self.dismiss_battle_defeat()
                wait_deadline = time.monotonic() + 5.0
                while curr_scene == Scene.UNKNOWN and time.monotonic() < wait_deadline:
                    time.sleep(0.25)
                    curr_scene, _ = self.detect_current_scene()
            elif curr_scene == Scene.MAIL and target != Scene.MAIL:
                logger.info("当前位于邮箱弹窗，先关闭邮箱再导航至 %s", target.name)
                try:
                    self.click_scene_element(SceneElement.BTN_MAIL_CLOSE)
                    time.sleep(0.35)
                    curr_scene, _ = self.detect_current_scene()
                except TemplateNotExistedError:
                    pass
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
                    self._goto_next_scene(next_page)
                    path.pop(0)
                    curr_scene = next_page
                except TargetNotNavigatedError:
                    # 跳转失败，检查当前在哪里，然后重新规划路线
                    curr_scene, _  = self.detect_current_scene()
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

    def _goto_next_scene(self, target: Scene) -> None:
        """跳转到相邻的scene

        Args:
            neighbor: 待跳转的scene
        
        Raises:
            TargetNotNavigatedError: 未能跳转到neighbor则抛出
        """
        curr_scene, screenshot = self.detect_current_scene()
        if target == curr_scene:
            return

        if target not in SCENE_GRAPH.neighbors(curr_scene):
            raise TargetNotNavigatedError

        to_click = SCENE_GRAPH[curr_scene, target]

        try:
            # 庭院底部卷轴目标：先确保卷轴展开（或目标按钮已直接可见）
            if curr_scene == Scene.COURTYARD and to_click in SCENE_ON_SCROLL:
                self._expand_courtyard(screenshot, target_element=to_click)
            if (
                curr_scene == Scene.EXPLORATION_STAGE
                and target == Scene.EXPLORATION_MAP
            ):
                confirm_tmpl = TEMPLATES.get(SceneElement.BTN_EXPLORE_EXIT_CONFIRM)
                popup_open = (
                    isinstance(confirm_tmpl, Template)
                    and confirm_tmpl.path.exists()
                    and find_image(screenshot, confirm_tmpl.image) is not None
                )
                if not popup_open:
                    self.click_scene_element(to_click)
                # 点击返回后会弹出「确认退出探索吗？」，需再点「确认」
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    cur, cur_screen = self.detect_current_scene()
                    if cur == target:
                        return
                    if (
                        isinstance(confirm_tmpl, Template)
                        and confirm_tmpl.path.exists()
                        and find_image(cur_screen, confirm_tmpl.image) is not None
                    ):
                        logger.info("检测到退出探索确认弹窗，点击「确认」")
                        self.click_scene_element(SceneElement.BTN_EXPLORE_EXIT_CONFIRM)
                        break
                    time.sleep(0.18)
                self.wait_for_scene(target)
                return

            self.click_scene_element(to_click)
            self.wait_for_scene(target)
        except Exception:
            raise TargetNotNavigatedError

    def _expand_courtyard(
        self,
        screenshot: np.ndarray,
        target_element: Optional[SceneElement] = None,
        *,
        retries: int = 3,
        wait_timeout: float = 3.0,
        interval: float = 0.25,
    ) -> None:
        """展开庭院底部卷轴（支持重试点击并在目标入口已可见时直接放行），失败抛出 TargetNotNavigatedError。"""

        def _is_expanded(frame: np.ndarray) -> bool:
            if find_image(frame, Courtyard.SCROLL_EXPANDED.image) is not None:
                return True
            if target_element is not None and self.exists_scene_element(
                target_element, screen=frame
            ):
                return True
            return False

        if _is_expanded(screenshot):
            return

        attempts = max(1, int(retries))
        cur_screen = screenshot
        for attempt in range(attempts):
            if attempt > 0:
                cur_screen = self.capturer.capture()
                if _is_expanded(cur_screen):
                    return
            try:
                self.click_scene_element(SceneElement.SCROLL_COLLAPSED, screen=cur_screen)
            except TemplateNotExistedError:
                if _is_expanded(self.capturer.capture()):
                    return

            deadline = time.monotonic() + wait_timeout
            while time.monotonic() < deadline:
                frame = self.capturer.capture()
                if _is_expanded(frame):
                    return
                time.sleep(interval)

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
        interval: float = 0.25,
    ):
        """等待某个template出现,等待超时抛出TimeoutError
        
        Args:
            target: 等待的图像
            timeout: 超时时间
            interval: 检查间隔(second)

        Raises:
            TimeoutError: 等待超时抛出
        """
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            curr_scene, _ = self.detect_current_scene()
            if curr_scene == target:
                return
            time.sleep(interval)

        raise TimeoutError

    def wait_for_scene_element(
        self, 
        target: SceneElement, 
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> Point:
        """等待template出现在屏幕上，等待超时抛出TimeoutError,成功返回中心点

        Args:
            target: 被等待的template
            timeout: 超时时间
            interval: 检查间隔
        Raises:
            TimeoutError: 超时抛出
        """
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            screen = self.capturer.capture()
            template = TEMPLATES[target]
            # OcrTemplate不支持waitfor
            if isinstance(template, OcrTemplate):
                raise TimeoutError

            if isinstance(template, Sequence):
                for version in template:
                    center = find_image(screen, version)
                    if center:
                        return center
            else:
                center = find_image(screen, template.image)
                if center:
                    return center

            time.sleep(interval)

        raise TimeoutError

    def wait_and_click_scene_element(
        self,
        element: SceneElement,
        timeout: float = 10.0,
        interval: float = 0.25,
    ) -> Point:
        """失败抛出TimeoutError或者TemplateNotExistedError, 成功返回点击的template的中心点"""
        self.wait_for_scene_element(element, timeout, interval)
        return self.click_scene_element(element)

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
        if result is None:
            return None
        return result[0].text