"""阴阳师自动化全流程 Demo 脚本（内置弱网等待与导航重试）。

演示完整日常链路：
1. 从启动页（TitleScreen）进入庭院，再导航到探索大地图；
2. 打开指定探索章节（默认第二十八章），重复刷取 2 轮探索；
3. 进入结界突破，完成 1 次结界突破攻打；
4. 自动关闭结界突破并返回庭院（Courtyard）。

运行方式（确保模拟器已连接 ADB，默认自动使用 evdev 拟人触控并支持三档托管节奏）：
    .venv/bin/python scripts/demo_daily_routine.py
    .venv/bin/python scripts/demo_daily_routine.py --buff exp --difficulty 困难 --schedule medium
"""

from __future__ import annotations

import argparse
import time
from typing import Callable, Literal, Optional

from onmyoji.bot import Bot
from onmyoji.capturer import ADBCapturer
from onmyoji.controller import create_controller
from onmyoji.device import connect_adb_device
from onmyoji.exceptions import TargetNotNavigatedError
from onmyoji.logger import DEFAULT_LOG_FILE, get_logger, setup_logging
from onmyoji.scheduler import AutoScheduleManager, normalize_schedule_profile
from onmyoji.tasks import (
    ExplorationConfig,
    ExplorationRunner,
    ExplorationStats,
    MonsterBuff,
    RealmRaidConfig,
    RealmRaidRunner,
    RealmRaidStats,
)
from onmyoji.types.scene import Scene
from onmyoji.types.types import Point


logger = get_logger("scripts.demo_daily_routine")

# 1600x900 探索大地图右侧“第二十八章”入口坐标
DEFAULT_CHAPTER_ENTRY = Point(1450, 680)

_BUFF_MAP: dict[str, MonsterBuff] = {
    "exp": MonsterBuff.EXP,
    "coin": MonsterBuff.COIN,
    "drop": MonsterBuff.DROP,
}


def wait_until_known_scene(
    bot: Bot,
    *,
    timeout: float = 30.0,
    interval: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
) -> Scene:
    """弱网启动或过场加载时等待界面离开 Scene.UNKNOWN。"""
    deadline = time_fn() + max(0.0, timeout)
    scene, _ = bot.detect_current_scene()
    while scene == Scene.UNKNOWN and time_fn() < deadline:
        sleep_fn(interval)
        scene, _ = bot.detect_current_scene()
    return scene


def navigate_with_retry(
    bot: Bot,
    target: Scene,
    *,
    retries: int = 4,
    retry_delay: float = 2.0,
    scene_wait_timeout: float = 25.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
) -> None:
    """带弱网重试与过场等待的导航封装，避免加载慢导致直接抛出 TargetNotNavigatedError。"""
    attempts = max(1, retries)
    for attempt in range(attempts):
        scene = wait_until_known_scene(
            bot,
            timeout=scene_wait_timeout,
            sleep_fn=sleep_fn,
            time_fn=time_fn,
        )
        if scene == target:
            return
        try:
            bot.navigate_to(target)
            return
        except (TargetNotNavigatedError, TimeoutError):
            if attempt + 1 >= attempts:
                raise
            logger.warning(
                "导航至 %s 因加载较慢未完成，%.1fs 后重试 (%d/%d)...",
                target.name,
                retry_delay,
                attempt + 1,
                attempts,
            )
            sleep_fn(retry_delay)


def run_demo_routine(
    bot: Bot,
    *,
    chapter_entry: Point = DEFAULT_CHAPTER_ENTRY,
    difficulty: Literal["困难", "普通"] = "困难",
    target_buffs: Optional[tuple[MonsterBuff, ...]] = None,
    nav_retries: int = 4,
    nav_retry_delay: float = 2.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    time_fn: Callable[[], float] = time.monotonic,
    explore_runner_factory=ExplorationRunner,
    realm_runner_factory=RealmRaidRunner,
) -> tuple[ExplorationStats, RealmRaidStats]:
    """执行演示流程：TitleScreen -> 探索 2 轮 -> 结界突破 1 次 -> 返回庭院。"""
    # Step 1: 等待初始画面加载完成，从启动页进入游戏并导航到探索大地图
    current_scene = wait_until_known_scene(
        bot, sleep_fn=sleep_fn, time_fn=time_fn
    )
    logger.info("[1/4] 当前场景: %s，正在导航至探索大地图...", current_scene.name)
    if current_scene == Scene.TITLE_SCREEN:
        navigate_with_retry(
            bot,
            Scene.COURTYARD,
            retries=nav_retries,
            retry_delay=nav_retry_delay,
            sleep_fn=sleep_fn,
            time_fn=time_fn,
        )
    navigate_with_retry(
        bot,
        Scene.EXPLORATION_MAP,
        retries=nav_retries,
        retry_delay=nav_retry_delay,
        sleep_fn=sleep_fn,
        time_fn=time_fn,
    )

    # Step 2: 重复刷 2 次探索章节
    logger.info(
        "[2/4] 开始重复刷 2 轮探索（难度: %s，筛选 buff: %s）...",
        difficulty,
        target_buffs or "不限",
    )
    explore_config = ExplorationConfig(
        difficulty=difficulty,
        repeat_chapter=True,
        chapter_entry_point=chapter_entry,
        max_chapters=2,
        # 演示脚本固定跑满 2 轮探索，实际挂机时可设为 True 以在突破券 30/30 时提前切去突破
        stop_on_realm_tickets_full=False,
        target_buffs=target_buffs,
        action_retries=4,
        enter_timeout=30.0,
        scene_wait_timeout=30.0,
    )
    explore_stats = explore_runner_factory(bot, explore_config).run()
    logger.info(
        "探索完成: 轮数=%d, 战斗=%d, 消耗体力=%d, 停止原因=%s",
        explore_stats.chapters_completed,
        explore_stats.battles_completed,
        explore_stats.stamina_consumed,
        explore_stats.stop_reason,
    )

    # Step 3: 导航到结界突破并刷 1 轮（打完当页 9 个直至自动刷新；同一玩家最多试 2 次，打不过即刷新）
    logger.info("[3/4] 正在导航至结界突破并执行 1 轮突破（打完当页 9 个直至自动刷新）...")
    navigate_with_retry(
        bot,
        Scene.REALM_RAID,
        retries=nav_retries,
        retry_delay=nav_retry_delay,
        sleep_fn=sleep_fn,
        time_fn=time_fn,
    )
    realm_config = RealmRaidConfig(
        max_rounds=1,
        max_attempts_per_target=2,
        refresh_on_target_failed=True,
        auto_refresh=True,
        skip_failed_targets=True,
        action_retries=4,
        attack_popup_timeout=12.0,
        scene_wait_timeout=30.0,
    )
    realm_stats = realm_runner_factory(bot, realm_config).run()
    logger.info(
        "结界突破完成: 攻打=%d, 胜=%d, 负=%d, 刷新=%d, 剩余券=%s, 停止原因=%s",
        realm_stats.battles_attempted,
        realm_stats.battles_won,
        realm_stats.battles_lost,
        realm_stats.refreshes,
        realm_stats.last_tickets,
        realm_stats.stop_reason,
    )

    # Step 4: 返回庭院
    logger.info("[4/4] 正在返回庭院...")
    navigate_with_retry(
        bot,
        Scene.COURTYARD,
        retries=nav_retries,
        retry_delay=nav_retry_delay,
        sleep_fn=sleep_fn,
        time_fn=time_fn,
    )
    logger.info("全部演示流程已完成，当前已回到庭院。")
    return explore_stats, realm_stats


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="阴阳师探索 + 结界突破全流程演示脚本")
    parser.add_argument(
        "--difficulty",
        choices=("困难", "普通"),
        default="困难",
        help="探索章节难度（默认：困难）",
    )
    parser.add_argument(
        "--buff",
        nargs="*",
        choices=("exp", "coin", "drop"),
        default=None,
        help="可选：仅刷带有指定奖励 buff 的怪物（如 --buff exp drop）",
    )
    parser.add_argument(
        "--chapter-x",
        type=int,
        default=DEFAULT_CHAPTER_ENTRY.x,
        help="探索大地图中目标章节入口 X 坐标（默认 1450）",
    )
    parser.add_argument(
        "--chapter-y",
        type=int,
        default=DEFAULT_CHAPTER_ENTRY.y,
        help="探索大地图中目标章节入口 Y 坐标（默认 680）",
    )
    parser.add_argument(
        "--log-level",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
        default="INFO",
        help="日志输出级别（默认：INFO）",
    )
    parser.add_argument(
        "--schedule",
        choices=("light", "medium", "heavy", "auto", "event"),
        default="medium",
        help="托管节奏档位：light（轻度）/ medium（中度）/ heavy（重度），默认 medium",
    )
    parser.add_argument(
        "--log-file",
        default=str(DEFAULT_LOG_FILE),
        help=f"日志文件路径（默认：{DEFAULT_LOG_FILE}；传空字符串禁用文件日志）",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    setup_logging(
        level=args.log_level,
        log_file=args.log_file or None,
    )
    profile = normalize_schedule_profile(args.schedule)
    schedule_mgr = AutoScheduleManager(profile=profile)
    logger.info(
        "托管节奏档位: %s（今日计划活跃约 %.1fh）",
        profile.label,
        schedule_mgr.expected_daily_active_hours,
    )
    device = connect_adb_device()
    bot = Bot(ADBCapturer(device), create_controller(device))

    target_buffs = (
        tuple(_BUFF_MAP[b] for b in args.buff) if args.buff else None
    )
    try:
        run_demo_routine(
            bot,
            chapter_entry=Point(args.chapter_x, args.chapter_y),
            difficulty=args.difficulty,
            target_buffs=target_buffs,
        )
    finally:
        schedule_mgr.account_active_time()
        schedule_mgr.save_state()


if __name__ == "__main__":
    main()
