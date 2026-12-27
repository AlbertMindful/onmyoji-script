from onmyoji.bot import Bot
from onmyoji.capturer import ADBCapturer
from onmyoji.controller import create_controller
from onmyoji.device import connect_adb_device
from onmyoji.logger import setup_logging
from onmyoji.types.scene import Scene


def main():
    setup_logging()
    device = connect_adb_device()
    bot = Bot(ADBCapturer(device), create_controller(device))
    bot.navigate_to(Scene.SHIKIGAMI_RECORDS)


if __name__ == "__main__":
    main()
