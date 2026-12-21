from typing import Protocol
from onmyoji.types.types import Point, Size
import adbutils
import random
import time

class Controller(Protocol):
    def click(self, x: Point, clickable_area: Size) -> Point:
        """在单击x点"""
        ...

    def swipe(self, start: Point, end: Point, duration: float = 0.5):
        """从start滑动到end,耗时duration"""
        ...


class ADBController:
    def __init__(self, device: adbutils.AdbDevice):
        self.device = device 

    def click(self, x: Point, clickable_area: Size) -> Point:
        # 依据 3-sigma 原则：标准差设为宽高的 1/6，使 99.7% 的点击落在按钮内
        sigma_x = max(1.0, clickable_area.width / 6.0)
        sigma_y = max(1.0, clickable_area.height / 6.0)

        # 生成正态分布坐标并做边界截断（Clamp），杜绝误点到按钮外
        click_x = int(random.gauss(x.x, sigma_x))
        click_y = int(random.gauss(x.y, sigma_y))

        click_x = max(
            x.x - clickable_area.width // 2, 
            min(click_x, x.x + clickable_area.width // 2)
        )

        click_y = max(
            x.y - clickable_area.height // 2, 
            min(click_y, x.y + clickable_area.height // 2)
        )

        # 模拟真实手指按压时长：熟练玩家轻快触控大约持续 45 ~ 95 毫秒
        press_duration = random.randint(45, 95)

        # 原位滑动技巧：起点与终点相同，即为“带按压时长的真实点击”
        self.device.shell(
            f"input swipe {click_x} {click_y} {click_x} {click_y} {press_duration}"
        )

        # 极短硬件抬手缓冲（0.03 ~ 0.07 秒），动作间自然节奏由任务层与拟人守卫统一控制
        time.sleep(random.uniform(0.03, 0.07))
        return Point(click_x, click_y)

    def swipe(self, start: Point, end: Point, duration: float = 0.5):
        """模拟手指在屏幕上从 start 滑动到 end。"""
        sx = int(round(start.x + random.gauss(0.0, 4.0)))
        sy = int(round(start.y + random.gauss(0.0, 4.0)))
        ex = int(round(end.x + random.gauss(0.0, 4.0)))
        ey = int(round(end.y + random.gauss(0.0, 4.0)))
        dur_ms = max(80, int(round(duration * 1000.0 * random.uniform(0.9, 1.12))))
        self.device.shell(f"input swipe {sx} {sy} {ex} {ey} {dur_ms}")
        time.sleep(random.uniform(0.10, 0.22))

