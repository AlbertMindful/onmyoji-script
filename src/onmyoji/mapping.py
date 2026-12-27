from typing import Sequence
import numpy as np
from .types.scene import Scene, SceneElement
from .graph import Graph
from .scenes import *
from .types.ocr_template import OcrTemplate


def get_list_different_version(
    images: list[tuple[int, np.ndarray]]
) -> list[np.ndarray]:
    return [x for _, x in images]


# =============================================================================
# 1. 场景特征映射（detect_current_scene 会遍历此表，仅放已准备好特征素材的场景；
#    后续补齐某个子界面的 label_*.png 后，把对应行从下方注释取消注释即可启用识别）
# =============================================================================
SCENE_TARGETS_MAP: dict[Scene, Sequence] = {
    # 邮箱弹窗可叠加在庭院/探索等界面上方，须排在底层场景之前识别
    Scene.MAIL: [SceneElement.LABEL_MAIL],
    Scene.COURTYARD: [
        [SceneElement.SCROLL_COLLAPSED],
        [SceneElement.SCROLL_EXPANDED],
        # 皮肤无关的庭院核心锚点兜底（避免自定义庭院皮肤/卷轴样式变更导致误判 UNKNOWN）
        [SceneElement.BTN_EXPLORATION, SceneElement.BTN_MAIL],
        [SceneElement.BTN_SHIKIGAMI_RECORDS, SceneElement.BTN_MAIL],
    ],
    Scene.TITLE_SCREEN: [SceneElement.BTN_START],
    Scene.EVOKE_ROOM: [SceneElement.LABEL_EVOKE],
    # 注意顺序：队伍预设弹窗叠加在式神录上方，须排在 SHIKIGAMI_RECORDS 之前
    Scene.SHIKIGAMI_PRESET: [SceneElement.LABEL_PRESET_PANEL],
    Scene.SHIKIGAMI_RECORDS: [SceneElement.LABEL_SHIKIGAMI_RECORDS],
    Scene.EXPLORATION_MAP: [SceneElement.LABEL_MAIN_STORY, SceneElement.BTN_REALM_RAID],
    # 悬赏封印弹窗（详情页须排在主页之前）
    Scene.WANTED_QUESTS_DETAIL: [
        SceneElement.LABEL_WANTED_QUESTS,
        SceneElement.LABEL_WANTED_DETAIL,
    ],
    Scene.WANTED_QUESTS: [SceneElement.LABEL_WANTED_QUESTS],
    Scene.EXPLORATION_CHAPTER: [SceneElement.BTN_EXPLORE_ENTER],
    Scene.SHIKIGAMI_CHALLENGE: [SceneElement.BTN_SHIKIGAMI_CHALLENGE],
    Scene.EXPLORATION_STAGE: [SceneElement.LABEL_EXPLORE_STAGE],
    # 注意顺序：SOUL_ZONE_DETAIL 包含 LABEL_SOUL_ZONE + BTN_CHALLENGE，须排在 SOUL_ZONE 之前
    Scene.SOUL_ZONE_DETAIL: [SceneElement.LABEL_SOUL_ZONE, SceneElement.BTN_CHALLENGE],
    Scene.SOUL_ZONE: [SceneElement.LABEL_SOUL_ZONE],
    # 觉醒材料详情页须排在觉醒之塔总览页之前
    Scene.AWAKENING_ZONE_DETAIL: [SceneElement.LABEL_AWAKENING_DETAIL, SceneElement.BTN_CHALLENGE],
    Scene.AWAKENING_ZONE: [SceneElement.LABEL_AWAKENING_ZONE],
    # 秘闻副本详情页须排在秘闻总览之前
    Scene.SECRET_ZONE_DETAIL: [
        SceneElement.LABEL_SECRET_ZONE_DETAIL,
        SceneElement.BTN_SECRET_ZONE_CHALLENGE,
    ],
    Scene.SECRET_ZONE: [SceneElement.LABEL_SECRET_ZONE],
    Scene.REALM_RAID: [SceneElement.LABEL_REALM_RAID],
    Scene.BATTLE_PREPARE: [SceneElement.BTN_BATTLE_PREPARE],
    Scene.BATTLE_DEFEAT: [
        [SceneElement.LABEL_BATTLE_DEFEAT],
        [SceneElement.BTN_BATTLE_RETRY_CANCEL],
    ],
    # --- 以下子界面特征素材准备好后，取消注释即可自动加入场景识别 ---
    # Scene.TOTEM_ZONE: [SceneElement.LABEL_TOTEM_ZONE],
    # Scene.SHIKIGAMI_DISPATCH: [SceneElement.LABEL_SHIKIGAMI_DISPATCH],
    # Scene.DEMON_SEAL: [SceneElement.LABEL_DEMON_SEAL],
    # Scene.HERO_TRIAL: [SceneElement.LABEL_HERO_TRIAL],
    # Scene.SIX_REALMS: [SceneElement.LABEL_SIX_REALMS],
    # Scene.CONTRACT_REALM: [SceneElement.LABEL_CONTRACT_REALM],
    # Scene.TOWN: [SceneElement.LABEL_TOWN],
    # Scene.GUILD: [SceneElement.LABEL_GUILD],
    # Scene.SHOP: [SceneElement.LABEL_SHOP],
    # Scene.TEAM: [SceneElement.LABEL_TEAM],
    # Scene.ONMYOJI_ARTS: [SceneElement.LABEL_ONMYOJI_ARTS],
    # Scene.FRIENDS: [SceneElement.LABEL_FRIENDS],
    # Scene.TALISMAN_PASS: [SceneElement.LABEL_TALISMAN_PASS],
    # Scene.WAREHOUSE: [SceneElement.LABEL_WAREHOUSE],
    # Scene.TRAVEL_INN: [SceneElement.LABEL_TRAVEL_INN],
    # Scene.COLLECTION: [SceneElement.LABEL_COLLECTION],
    # Scene.WANTED_QUESTS: [SceneElement.LABEL_WANTED_QUESTS],
    # Scene.JIZO_STATUE: [SceneElement.LABEL_JIZO_STATUE],
    # Scene.MAIL: [SceneElement.LABEL_MAIL],
    # Scene.SHRINE: [SceneElement.LABEL_SHRINE],
    # Scene.MEMORY_SCROLL: [SceneElement.LABEL_MEMORY_SCROLL],
    # Scene.EVOKE_SHOP: [SceneElement.LABEL_EVOKE_SHOP],
}


# =============================================================================
# 2. 阴阳师完整 UI 导航拓扑图（边权重为触发跳转的 SceneElement）
# =============================================================================
SCENE_GRAPH = Graph(
    {
        # --- 启动页 -> 庭院 ---
        (Scene.TITLE_SCREEN, Scene.COURTYARD): SceneElement.BTN_START,

        # --- 庭院 <-> 庭院直达场景（灯笼/建筑/顶部图标，无需展开卷轴） ---
        (Scene.COURTYARD, Scene.EXPLORATION_MAP): SceneElement.BTN_EXPLORATION,
        (Scene.EXPLORATION_MAP, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.EVOKE_ROOM): SceneElement.BTN_EVOKE,
        (Scene.EVOKE_ROOM, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.TOWN): SceneElement.BTN_TOWN,
        (Scene.TOWN, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.WANTED_QUESTS): SceneElement.BTN_WANTED_QUESTS,
        (Scene.WANTED_QUESTS, Scene.COURTYARD): SceneElement.BTN_REALM_CLOSE,
        (Scene.WANTED_QUESTS_DETAIL, Scene.WANTED_QUESTS): SceneElement.BTN_REALM_CLOSE,

        (Scene.COURTYARD, Scene.JIZO_STATUE): SceneElement.BTN_JIZO_STATUE,
        (Scene.JIZO_STATUE, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.MAIL): SceneElement.BTN_MAIL,
        (Scene.MAIL, Scene.COURTYARD): SceneElement.BTN_MAIL_CLOSE,

        # --- 庭院 <-> 底部卷轴场景（须位于 SCENE_ON_SCROLL，进入前自动展开卷轴） ---
        (Scene.COURTYARD, Scene.SHIKIGAMI_RECORDS): SceneElement.BTN_SHIKIGAMI_RECORDS,
        (Scene.SHIKIGAMI_RECORDS, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.ONMYOJI_ARTS): SceneElement.BTN_ONMYOJI,
        (Scene.ONMYOJI_ARTS, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.FRIENDS): SceneElement.BTN_FRIENDS,
        (Scene.FRIENDS, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.TALISMAN_PASS): SceneElement.BTN_TALISMAN_PASS,
        (Scene.TALISMAN_PASS, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.SHOP): SceneElement.BTN_SHOP,
        (Scene.SHOP, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.GUILD): SceneElement.BTN_GUILD,
        (Scene.GUILD, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.TEAM): SceneElement.BTN_TEAM,
        (Scene.TEAM, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.WAREHOUSE): SceneElement.BTN_WAREHOUSE,
        (Scene.WAREHOUSE, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.TRAVEL_INN): SceneElement.BTN_TRAVEL_INN,
        (Scene.TRAVEL_INN, Scene.COURTYARD): SceneElement.BTN_RETURN,

        (Scene.COURTYARD, Scene.COLLECTION): SceneElement.BTN_COLLECTION,
        (Scene.COLLECTION, Scene.COURTYARD): SceneElement.BTN_RETURN,

        # --- 召唤屋 <-> 子界面 ---
        (Scene.EVOKE_ROOM, Scene.SHRINE): SceneElement.BTN_SHRINE,
        (Scene.SHRINE, Scene.EVOKE_ROOM): SceneElement.BTN_RETURN,

        (Scene.EVOKE_ROOM, Scene.MEMORY_SCROLL): SceneElement.BTN_MEMORY_SCROLL,
        (Scene.MEMORY_SCROLL, Scene.EVOKE_ROOM): SceneElement.BTN_RETURN,

        (Scene.EVOKE_ROOM, Scene.EVOKE_SHOP): SceneElement.STORE_EVOKE,
        (Scene.EVOKE_SHOP, Scene.EVOKE_ROOM): SceneElement.BTN_RETURN,

        # --- 探索地图 <-> 底部全部副本入口 ---
        (Scene.EXPLORATION_MAP, Scene.AWAKENING_ZONE): SceneElement.BTN_EVO_MATERIALS,
        (Scene.AWAKENING_ZONE, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.SOUL_ZONE): SceneElement.BTN_SOUL_ZONE,
        (Scene.SOUL_ZONE, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.REALM_RAID): SceneElement.BTN_REALM_RAID,
        (Scene.REALM_RAID, Scene.EXPLORATION_MAP): SceneElement.BTN_REALM_CLOSE,

        (Scene.EXPLORATION_MAP, Scene.TOTEM_ZONE): SceneElement.BTN_TOTEM_ZONE,
        (Scene.TOTEM_ZONE, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.SHIKIGAMI_DISPATCH): SceneElement.BTN_SHIKIGAMI_DISPATCH,
        (Scene.SHIKIGAMI_DISPATCH, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.SECRET_ZONE): SceneElement.BTN_SECRET_ZONE,
        (Scene.SECRET_ZONE, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.DEMON_SEAL): SceneElement.BTN_DEMON_SEAL,
        (Scene.DEMON_SEAL, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.HERO_TRIAL): SceneElement.BTN_HERO_TRIAL,
        (Scene.HERO_TRIAL, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.SIX_REALMS): SceneElement.BTN_SIX_REALMS,
        (Scene.SIX_REALMS, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        (Scene.EXPLORATION_MAP, Scene.CONTRACT_REALM): SceneElement.BTN_CONTRACT_REALM,
        (Scene.CONTRACT_REALM, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        # --- 探索章节 & 探索副本内 & 式神挑战 ---
        (Scene.EXPLORATION_CHAPTER, Scene.EXPLORATION_STAGE): SceneElement.BTN_EXPLORE_ENTER,
        (Scene.EXPLORATION_CHAPTER, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,
        (Scene.SHIKIGAMI_CHALLENGE, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,
        (Scene.EXPLORATION_STAGE, Scene.EXPLORATION_MAP): SceneElement.BTN_RETURN,

        # --- 御魂副本详情 -> 御魂总览 ---
        (Scene.SOUL_ZONE_DETAIL, Scene.SOUL_ZONE): SceneElement.BTN_RETURN,

        # --- 觉醒材料详情 -> 觉醒之塔总览 ---
        (Scene.AWAKENING_ZONE_DETAIL, Scene.AWAKENING_ZONE): SceneElement.BTN_RETURN,

        # --- 秘闻副本详情 -> 秘闻总览 ---
        (Scene.SECRET_ZONE_DETAIL, Scene.SECRET_ZONE): SceneElement.BTN_REALM_CLOSE,

        # --- 式神录 <-> 预设 ---
        (Scene.SHIKIGAMI_RECORDS, Scene.SHIKIGAMI_PRESET): SceneElement.LABEL_PRESET,
        (Scene.SHIKIGAMI_PRESET, Scene.SHIKIGAMI_RECORDS): SceneElement.LABEL_PRESET,
    }
)


# =============================================================================
# 3. SceneElement -> Template 映射（除已准备好的旋转灯笼外，全部保持懒加载）
# =============================================================================
TEMPLATES: dict[SceneElement, Template | Sequence[Template | np.ndarray] | OcrTemplate] = {
    # 通用 & 启动页
    SceneElement.BTN_RETURN: General.BTN_RETURN,
    SceneElement.BTN_ONMYOJI_MINI: General.BTN_ONMYOJI_MINI,
    SceneElement.OCR_STAMINA: General.OCR_STAMINA,
    SceneElement.LABEL_RECONNECTING: General.LABEL_RECONNECTING,
    SceneElement.BTN_START: TitleScreen.BTN_START,

    # 庭院（兼容默认主题、传统卷轴与青绿山水等新主题）
    SceneElement.SCROLL_EXPANDED: (
        Courtyard.SCROLL_EXPANDED,
        Courtyard.SCROLL_EXPANDED_THEME2,
        Courtyard.SCROLL_EXPANDED_THEME3,
    ),
    SceneElement.SCROLL_COLLAPSED: (Courtyard.SCROLL_COLLAPSED, Courtyard.SCROLL_COLLAPSED_THEME2),
    SceneElement.BTN_SHIKIGAMI_RECORDS: Courtyard.BTN_SHIKIGAMI_RECORDS,
    SceneElement.BTN_ONMYOJI: (Courtyard.BTN_ONMYOJI, Courtyard.BTN_ONMYOJI_THEME2),
    SceneElement.BTN_FRIENDS: (Courtyard.BTN_FRIENDS, Courtyard.BTN_FRIENDS_THEME2),
    SceneElement.BTN_TALISMAN_PASS: (Courtyard.BTN_TALISMAN_PASS, Courtyard.BTN_TALISMAN_PASS_THEME2),
    SceneElement.BTN_SHOP: (Courtyard.BTN_SHOP, Courtyard.BTN_SHOP_THEME2),
    SceneElement.BTN_GUILD: (Courtyard.BTN_GUILD, Courtyard.BTN_GUILD_THEME2),
    SceneElement.BTN_TEAM: (Courtyard.BTN_TEAM, Courtyard.BTN_TEAM_THEME2),
    SceneElement.BTN_WAREHOUSE: (Courtyard.BTN_WAREHOUSE, Courtyard.BTN_WAREHOUSE_THEME2),
    SceneElement.BTN_TRAVEL_INN: (Courtyard.BTN_TRAVEL_INN, Courtyard.BTN_TRAVEL_INN_THEME2),
    SceneElement.BTN_COLLECTION: (Courtyard.BTN_COLLECTION, Courtyard.BTN_COLLECTION_THEME2),
    SceneElement.BTN_EXPLORATION: get_list_different_version(
        Template.generate_rotated_templates(
            Courtyard.BTN_EXPLORATION.image,
            min_angle=-12,
            max_angle=12,
            step=2,
        )
    ),
    SceneElement.BTN_EVOKE: get_list_different_version(
        Template.generate_rotated_templates(
            Courtyard.BTN_EVOKE.image,
            min_angle=-12,
            max_angle=12,
            step=2,
        )
    ),
    SceneElement.BTN_DAILY_TASKS: Courtyard.BTN_DAILY_TASKS,
    SceneElement.BTN_WANTED_QUESTS: (Courtyard.BTN_WANTED_QUESTS, Courtyard.BTN_WANTED_QUESTS_V2),
    SceneElement.BTN_JIZO_STATUE: Courtyard.BTN_JIZO_STATUE,
    SceneElement.BTN_TOWN: Courtyard.BTN_TOWN,
    SceneElement.BTN_ACTIVITY_DRAWER: Courtyard.BTN_ACTIVITY_DRAWER,
    SceneElement.BTN_DAILY_GIFT: Courtyard.BTN_DAILY_GIFT,
    SceneElement.BTN_MAIL: Courtyard.BTN_MAIL,
    SceneElement.BTN_SAKURA_MENU: Courtyard.BTN_SAKURA_MENU,
    SceneElement.BTN_CHAT: Courtyard.BTN_CHAT,

    # 召唤屋
    SceneElement.LABEL_EVOKE: EvokeRoom.LABEL_EVOKE,
    SceneElement.BTN_SHRINE: EvokeRoom.BTN_SHRINE,
    SceneElement.BTN_MEMORY_SCROLL: EvokeRoom.BTN_MEMORY_SCROLL,
    SceneElement.STORE_EVOKE: EvokeRoom.STORE_EVOKE,

    # 式神录（兼容默认主题与新式神录主题）
    SceneElement.LABEL_SHIKIGAMI_RECORDS: ShikigamiRecords.LABEL_SHIKIGAMI_RECORDS,
    SceneElement.LABEL_MY_SHIKIGAMI: (ShikigamiRecords.LABEL_MY_SHIKIGAMI, ShikigamiRecords.LABEL_MY_SHIKIGAMI_THEME2),
    SceneElement.LABEL_PRESET: ShikigamiRecords.LABEL_PRESET,
    SceneElement.LABEL_PRESET_PANEL: (ShikigamiRecords.LABEL_PRESET_PANEL, ShikigamiRecords.LABEL_PRESET_PANEL_THEME2),
    SceneElement.BTN_PRESET_EQUIP: (ShikigamiRecords.BTN_PRESET_EQUIP, ShikigamiRecords.BTN_PRESET_EQUIP_THEME2),
    SceneElement.BTN_SHIKIGAMI_SEARCH: (ShikigamiRecords.BTN_SEARCH, ShikigamiRecords.BTN_SEARCH_THEME2),
    SceneElement.BTN_SHIKIGAMI_FILTER: (ShikigamiRecords.BTN_FILTER, ShikigamiRecords.BTN_FILTER_THEME2),

    # 探索地图
    SceneElement.BTN_EVO_MATERIALS: ExplorationMap.BTN_EVO_MATERIALS,
    SceneElement.BTN_SOUL_ZONE: ExplorationMap.BTN_SOUL_ZONE,
    SceneElement.BTN_REALM_RAID: ExplorationMap.BTN_REALM_RAID,
    SceneElement.BTN_TOTEM_ZONE: ExplorationMap.BTN_TOTEM_ZONE,
    SceneElement.BTN_SHIKIGAMI_DISPATCH: ExplorationMap.BTN_SHIKIGAMI_DISPATCH,
    SceneElement.BTN_SECRET_ZONE: ExplorationMap.BTN_SECRET_ZONE,
    SceneElement.BTN_DEMON_SEAL: ExplorationMap.BTN_DEMON_SEAL,
    SceneElement.BTN_HERO_TRIAL: ExplorationMap.BTN_HERO_TRIAL,
    SceneElement.BTN_SIX_REALMS: ExplorationMap.BTN_SIX_REALMS,
    SceneElement.BTN_CONTRACT_REALM: ExplorationMap.BTN_CONTRACT_REALM,
    SceneElement.LABEL_MAIN_STORY: ExplorationMap.LABEL_MAIN_STORY,
    SceneElement.OCR_EXPLORE_CHALLENGE_TICKET: ExplorationMap.OCR_CHALLENGE_TICKET,
    SceneElement.OCR_EXPLORE_MAP_REALM_TICKET: ExplorationMap.OCR_REALM_TICKET,

    # 子界面特征标签（懒加载）
    SceneElement.LABEL_SOUL_ZONE: SubScenes.LABEL_SOUL_ZONE,
    SceneElement.LABEL_AWAKENING_ZONE: AwakeningZone.LABEL_AWAKENING_ZONE,
    SceneElement.LABEL_AWAKENING_DETAIL: AwakeningZone.LABEL_AWAKENING_DETAIL,
    SceneElement.LABEL_REALM_RAID: SubScenes.LABEL_REALM_RAID,
    SceneElement.LABEL_TOTEM_ZONE: SubScenes.LABEL_TOTEM_ZONE,
    SceneElement.LABEL_SHIKIGAMI_DISPATCH: SubScenes.LABEL_SHIKIGAMI_DISPATCH,
    SceneElement.LABEL_SECRET_ZONE: SubScenes.LABEL_SECRET_ZONE,
    SceneElement.LABEL_DEMON_SEAL: SubScenes.LABEL_DEMON_SEAL,
    SceneElement.LABEL_HERO_TRIAL: SubScenes.LABEL_HERO_TRIAL,
    SceneElement.LABEL_SIX_REALMS: SubScenes.LABEL_SIX_REALMS,
    SceneElement.LABEL_CONTRACT_REALM: SubScenes.LABEL_CONTRACT_REALM,
    SceneElement.LABEL_TOWN: SubScenes.LABEL_TOWN,
    SceneElement.LABEL_GUILD: SubScenes.LABEL_GUILD,
    SceneElement.LABEL_SHOP: SubScenes.LABEL_SHOP,
    SceneElement.LABEL_TEAM: SubScenes.LABEL_TEAM,
    SceneElement.LABEL_ONMYOJI_ARTS: SubScenes.LABEL_ONMYOJI_ARTS,
    SceneElement.LABEL_FRIENDS: SubScenes.LABEL_FRIENDS,
    SceneElement.LABEL_TALISMAN_PASS: SubScenes.LABEL_TALISMAN_PASS,
    SceneElement.LABEL_WAREHOUSE: SubScenes.LABEL_WAREHOUSE,
    SceneElement.LABEL_TRAVEL_INN: SubScenes.LABEL_TRAVEL_INN,
    SceneElement.LABEL_COLLECTION: SubScenes.LABEL_COLLECTION,
    SceneElement.LABEL_WANTED_QUESTS: SubScenes.LABEL_WANTED_QUESTS,
    SceneElement.LABEL_JIZO_STATUE: SubScenes.LABEL_JIZO_STATUE,
    SceneElement.LABEL_MAIL: Mail.LABEL_MAIL,
    SceneElement.LABEL_SHRINE: SubScenes.LABEL_SHRINE,
    SceneElement.LABEL_MEMORY_SCROLL: SubScenes.LABEL_MEMORY_SCROLL,
    SceneElement.LABEL_EVOKE_SHOP: SubScenes.LABEL_EVOKE_SHOP,

    # 探索章节 & 探索副本内
    SceneElement.BTN_EXPLORE_TEAM_UP: ExplorationChapter.BTN_TEAM_UP,
    SceneElement.BTN_EXPLORE_ENTER: ExplorationChapter.BTN_ENTER,
    SceneElement.OCR_EXPLORE_CHAPTER_TITLE: ExplorationChapter.OCR_CHAPTER_TITLE,
    SceneElement.OCR_EXPLORE_CHAPTER_STAMINA: ExplorationChapter.OCR_STAMINA,
    SceneElement.OCR_EXPLORE_REALM_TICKET: ExplorationChapter.OCR_REALM_TICKET,
    SceneElement.OCR_EXPLORE_NORMAL: ExplorationChapter.OCR_NORMAL,
    SceneElement.OCR_EXPLORE_HARD: ExplorationChapter.OCR_HARD,
    SceneElement.LABEL_EXPLORE_STAGE: ExplorationStage.LABEL_STAGE,
    SceneElement.ICON_EXPLORE_BATTLE: ExplorationStage.ICON_BATTLE,
    SceneElement.ICON_EXPLORE_BOSS: ExplorationStage.ICON_BOSS,
    SceneElement.ICON_EXPLORE_CHEST: ExplorationStage.ICON_CHEST,
    SceneElement.ICON_EXPLORE_TEAM_UNLOCKED: ExplorationStage.ICON_TEAM_UNLOCKED,
    SceneElement.BTN_EXPLORE_EXIT_CONFIRM: ExplorationStage.BTN_EXIT_CONFIRM,
    SceneElement.BUFF_EXPLORE_EXP: ExplorationStage.BUFF_EXP,
    SceneElement.BUFF_EXPLORE_COIN: ExplorationStage.BUFF_COIN,
    SceneElement.BUFF_EXPLORE_DROP: ExplorationStage.BUFF_DROP,
    SceneElement.BTN_EXPLORE_SHIKIGAMI_MINI: ExplorationStage.BTN_SHIKIGAMI_MINI,
    SceneElement.BTN_EXPLORE_TEAM_PRESET: ExplorationStage.BTN_TEAM_PRESET,
    SceneElement.OCR_EXPLORE_SAKURA_MOCHI: ExplorationStage.OCR_SAKURA_MOCHI,

    # 御魂副本
    SceneElement.BTN_SOUL_TEAM_UP: SoulZone.BTN_TEAM_UP,
    SceneElement.BTN_CHALLENGE: SoulZone.BTN_CHALLENGE,
    SceneElement.BTN_SOUL_SHIKIGAMI_MINI: SoulZone.BTN_SHIKIGAMI_MINI,
    SceneElement.BTN_SOUL_TEAM_PRESET: SoulZone.BTN_TEAM_PRESET,
    SceneElement.ICON_SOUL_TEAM_UNLOCKED: SoulZone.ICON_TEAM_UNLOCKED,
    SceneElement.OCR_SOUL_STORAGE: SoulZone.OCR_STORAGE,
    SceneElement.OCR_SOUL_GOLDEN_SCALES: SoulZone.OCR_GOLDEN_SCALES,
    SceneElement.OCR_SOUL_TICKET: SoulZone.OCR_TICKET,
    SceneElement.OCR_SOUL_OROCHI_CARD: SoulZone.OCR_OROCHI_CARD,
    SceneElement.OCR_SOUL_TAB_OROCHI: SoulZone.OCR_TAB_OROCHI,
    SceneElement.OCR_SOUL_TAB_SOUGENBI: SoulZone.OCR_TAB_SOUGENBI,
    SceneElement.OCR_SOUL_TAB_HIMIKO: SoulZone.OCR_TAB_HIMIKO,
    SceneElement.OCR_SOUL_TAB_SEA: SoulZone.OCR_TAB_SEA,
    SceneElement.OCR_SOUL_STAGE_1: SoulZone.OCR_STAGE_1,
    SceneElement.OCR_SOUL_STAGE_2: SoulZone.OCR_STAGE_2,
    SceneElement.OCR_SOUL_STAGE_3: SoulZone.OCR_STAGE_3,
    SceneElement.OCR_SOUL_STAGE_4: SoulZone.OCR_STAGE_4,
    SceneElement.OCR_SOUL_STAGE_BOTTOM: SoulZone.OCR_STAGE_BOTTOM,

    # 觉醒材料副本
    SceneElement.OCR_AWAKENING_MATERIAL_HIGH: AwakeningZone.OCR_MATERIAL_HIGH,
    SceneElement.OCR_AWAKENING_MATERIAL_MID: AwakeningZone.OCR_MATERIAL_MID,
    SceneElement.OCR_AWAKENING_MATERIAL_LOW: AwakeningZone.OCR_MATERIAL_LOW,
    SceneElement.OCR_AWAKENING_STAMINA: AwakeningZone.OCR_STAMINA,

    # 悬赏封印
    SceneElement.LABEL_WANTED_DETAIL: WantedQuests.LABEL_WANTED_DETAIL,
    SceneElement.BTN_WANTED_GO: WantedQuests.BTN_GO,

    # 秘闻副本
    SceneElement.BTN_SECRET_ZONE_ENTER: SecretZone.BTN_ENTER,
    SceneElement.LABEL_SECRET_ZONE_DETAIL: SecretZone.LABEL_DETAIL,
    SceneElement.BTN_SECRET_ZONE_CHALLENGE: SecretZone.BTN_CHALLENGE,

    # 式神挑战（式神碎片）
    SceneElement.BTN_SHIKIGAMI_CHALLENGE: ShikigamiChallenge.BTN_CHALLENGE,
    SceneElement.OCR_SHIKIGAMI_CHALLENGE_TICKET: ShikigamiChallenge.OCR_TICKET,

    # 结界突破
    SceneElement.BTN_REALM_CLOSE: RealmRaid.BTN_CLOSE,
    SceneElement.ICON_REALM_BROKEN: RealmRaid.ICON_BROKEN,
    SceneElement.ICON_REALM_REWARD: RealmRaid.ICON_REWARD,
    SceneElement.BTN_REALM_REFRESH: RealmRaid.BTN_REFRESH,
    SceneElement.BTN_REALM_ATTACK: RealmRaid.BTN_ATTACK,
    SceneElement.BTN_REALM_SHIKIGAMI_MINI: RealmRaid.BTN_SHIKIGAMI_MINI,
    SceneElement.ICON_REALM_TEAM_UNLOCKED: RealmRaid.ICON_TEAM_UNLOCKED,
    SceneElement.OCR_REALM_RAID_TICKET: RealmRaid.OCR_TICKET,
    SceneElement.OCR_REALM_REFRESH_TEXT: RealmRaid.OCR_REFRESH_TEXT,
    SceneElement.OCR_REALM_REWARD_CONTINUE: RealmRaid.OCR_REWARD_CONTINUE,

    # 战斗
    SceneElement.BTN_BATTLE_PREPARE: Battle.BTN_PREPARE,
    SceneElement.OCR_BATTLE_PREPARE: Battle.OCR_PREPARE,
    SceneElement.OCR_BATTLE_SPEED: Battle.OCR_SPEED,
    SceneElement.OCR_BATTLE_AUTO: Battle.OCR_AUTO,
    SceneElement.ICON_REWARD_REALM_TICKET: Battle.ICON_REWARD_REALM_TICKET,
    SceneElement.BTN_BATTLE_RETRY_CANCEL: Battle.BTN_RETRY_CANCEL,
    SceneElement.LABEL_BATTLE_DEFEAT: Battle.LABEL_DEFEAT,

    # 邮箱与万华牌
    SceneElement.ICON_MAIL: Mail.ICON_MAIL,
    SceneElement.BTN_MAIL_CLAIM_ALL: Mail.BTN_CLAIM_ALL,
    SceneElement.BTN_MAIL_READ_ALL: Mail.BTN_READ_ALL,
    SceneElement.BTN_MAIL_CLOSE: Mail.BTN_CLOSE,
    SceneElement.LABEL_REWARD_POPUP: Mail.LABEL_REWARD_POPUP,
    SceneElement.BTN_WANHUA_SKIP: Mail.BTN_WANHUA_SKIP,
    SceneElement.LABEL_WANHUA_RESULT: Mail.LABEL_WANHUA_RESULT,
    SceneElement.BTN_WANHUA_CLOSE: Mail.BTN_WANHUA_CLOSE,
}


# =============================================================================
# 4. 位于庭院底部卷轴内的入口（从庭院跳转这些目标前，需先展开卷轴）
# =============================================================================
SCENE_ON_SCROLL: list[SceneElement] = [
    SceneElement.BTN_SHIKIGAMI_RECORDS,
    SceneElement.BTN_ONMYOJI,
    SceneElement.BTN_FRIENDS,
    SceneElement.BTN_TALISMAN_PASS,
    SceneElement.BTN_SHOP,
    SceneElement.BTN_GUILD,
    SceneElement.BTN_TEAM,
    SceneElement.BTN_WAREHOUSE,
    SceneElement.BTN_TRAVEL_INN,
    SceneElement.BTN_COLLECTION,
]
