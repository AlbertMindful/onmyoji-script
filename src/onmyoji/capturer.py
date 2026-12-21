from typing import Protocol
import cv2
import numpy as np
import adbutils

class Capturer(Protocol):
    def capture(self) -> np.ndarray:
        """返回屏幕图像"""
        ...


class ADBCapturer:
    def __init__(self, device: adbutils.AdbDevice):
        self.device = device

    def capture(self) -> np.ndarray:
        rgb = np.asarray(self.device.screenshot())
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
