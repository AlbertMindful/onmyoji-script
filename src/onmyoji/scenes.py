from .types.template import Template
from .types.ocr_template import OcrTemplate
from .types.types import Point
from .assets.path import AssetsPath


class General:
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)
    BTN_ONMYOJI_MINI = Template(AssetsPath.BTN_ONMYOJI_MINI)
    OCR_STAMINA = OcrTemplate(roi=(Point(1170, 14), Point(1315, 66)))
    LABEL_RECONNECTING = Template(
        AssetsPath.LABEL_RECONNECTING,
        roi=(Point(680, 390), Point(1020, 515)),
    )


class TitleScreen:
    BTN_START = Template(AssetsPath.BTN_START, roi=(Point(450, 500), Point(1150, 890)))


class Courtyard:
    SCROLL_EXPANDED = Template(AssetsPath.SCROLL_EXPANDED, roi=(Point(1450, 700), Point(1600, 900)))
    SCROLL_EXPANDED_THEME2 = Template(AssetsPath.SCROLL_EXPANDED_THEME2, roi=(Point(1450, 700), Point(1600, 900)))
    SCROLL_EXPANDED_THEME3 = Template(AssetsPath.SCROLL_EXPANDED_THEME3, roi=(Point(1450, 700), Point(1600, 900)))
    SCROLL_COLLAPSED = Template(AssetsPath.SCROLL_COLLAPSED, roi=(Point(1410, 725), Point(1590, 895)))
    SCROLL_COLLAPSED_THEME2 = Template(AssetsPath.SCROLL_COLLAPSED_THEME2, roi=(Point(1410, 725), Point(1590, 895)))
    BTN_SHIKIGAMI_RECORDS = Template(AssetsPath.BTN_SHIKIGAMI_RECORDS)
    BTN_ONMYOJI = Template(AssetsPath.BTN_ONMYOJI)
    BTN_ONMYOJI_THEME2 = Template(AssetsPath.BTN_ONMYOJI_THEME2)
    BTN_FRIENDS = Template(AssetsPath.BTN_FRIENDS)
    BTN_FRIENDS_THEME2 = Template(AssetsPath.BTN_FRIENDS_THEME2)
    BTN_TALISMAN_PASS = Template(AssetsPath.BTN_TALISMAN_PASS)
    BTN_TALISMAN_PASS_THEME2 = Template(AssetsPath.BTN_TALISMAN_PASS_THEME2)
    BTN_SHOP = Template(AssetsPath.BTN_SHOP)
    BTN_SHOP_THEME2 = Template(AssetsPath.BTN_SHOP_THEME2)
    BTN_GUILD = Template(AssetsPath.BTN_GUILD)
    BTN_GUILD_THEME2 = Template(AssetsPath.BTN_GUILD_THEME2)
    BTN_TEAM = Template(AssetsPath.BTN_TEAM)
    BTN_TEAM_THEME2 = Template(AssetsPath.BTN_TEAM_THEME2)
    BTN_WAREHOUSE = Template(AssetsPath.BTN_WAREHOUSE)
    BTN_WAREHOUSE_THEME2 = Template(AssetsPath.BTN_WAREHOUSE_THEME2)
    BTN_TRAVEL_INN = Template(AssetsPath.BTN_TRAVEL_INN)
    BTN_TRAVEL_INN_THEME2 = Template(AssetsPath.BTN_TRAVEL_INN_THEME2)
    BTN_COLLECTION = Template(AssetsPath.BTN_COLLECTION)
    BTN_COLLECTION_THEME2 = Template(AssetsPath.BTN_COLLECTION_THEME2)
    BTN_EVOKE = Template(AssetsPath.BTN_EVOKE)
    BTN_EXPLORATION = Template(AssetsPath.BTN_EXPLORE)
    BTN_DAILY_TASKS = Template(AssetsPath.BTN_DAILY_TASKS)
    BTN_WANTED_QUESTS = Template(AssetsPath.BTN_WANTED_QUESTS)
    BTN_WANTED_QUESTS_V2 = Template(
        AssetsPath.BTN_WANTED_QUESTS_V2,
        roi=(Point(240, 220), Point(960, 560)),
    )
    BTN_JIZO_STATUE = Template(AssetsPath.BTN_JIZO_STATUE)
    BTN_TOWN = Template(AssetsPath.BTN_TOWN)
    BTN_ACTIVITY_DRAWER = Template(AssetsPath.BTN_ACTIVITY_DRAWER)
    BTN_DAILY_GIFT = Template(AssetsPath.BTN_DAILY_GIFT)
    BTN_MAIL = Template(AssetsPath.BTN_MAIL)
    BTN_SAKURA_MENU = Template(AssetsPath.BTN_SAKURA_MENU)
    BTN_CHAT = Template(AssetsPath.BTN_CHAT)


class EvokeRoom:
    LABEL_EVOKE = Template(AssetsPath.LABEL_EVOKE, roi=(Point(155, 0), Point(350, 120)))
    BTN_SHRINE = Template(AssetsPath.BTN_SHRINE)
    BTN_MEMORY_SCROLL = Template(AssetsPath.BTN_MEMORY_SCROLL)
    STORE_EVOKE = Template(AssetsPath.STORE_EVOKE)
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class ShikigamiRecords:
    LABEL_SHIKIGAMI_RECORDS = Template(AssetsPath.LABEL_SHIKIGAMI_RECORDS, roi=(Point(70, 0), Point(310, 115)))
    LABEL_MY_SHIKIGAMI = Template(AssetsPath.LABEL_MY_SHIKIGAMI)
    LABEL_MY_SHIKIGAMI_THEME2 = Template(AssetsPath.LABEL_MY_SHIKIGAMI_THEME2)
    LABEL_PRESET = Template(AssetsPath.LABEL_PRESET)
    LABEL_PRESET_PANEL = Template(AssetsPath.LABEL_PRESET_PANEL, roi=(Point(855, 50), Point(1125, 215)))
    LABEL_PRESET_PANEL_THEME2 = Template(AssetsPath.LABEL_PRESET_PANEL_THEME2, roi=(Point(855, 50), Point(1125, 215)))
    BTN_PRESET_EQUIP = Template(AssetsPath.BTN_PRESET_EQUIP)
    BTN_PRESET_EQUIP_THEME2 = Template(AssetsPath.BTN_PRESET_EQUIP_THEME2)
    BTN_SEARCH = Template(AssetsPath.BTN_SHIKIGAMI_SEARCH)
    BTN_SEARCH_THEME2 = Template(AssetsPath.BTN_SHIKIGAMI_SEARCH_THEME2)
    BTN_FILTER = Template(AssetsPath.BTN_SHIKIGAMI_FILTER)
    BTN_FILTER_THEME2 = Template(AssetsPath.BTN_SHIKIGAMI_FILTER_THEME2)
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class ExplorationMap:
    BTN_EVO_MATERIALS = Template(AssetsPath.BTN_EVO_MATERIALS)
    BTN_SOUL_ZONE = Template(AssetsPath.BTN_SOUL_ZONE)
    BTN_REALM_RAID = Template(AssetsPath.BTN_REALM_RAID, roi=(Point(260, 750), Point(445, 900)))
    BTN_TOTEM_ZONE = Template(AssetsPath.BTN_TOTEM_ZONE)
    BTN_SHIKIGAMI_DISPATCH = Template(AssetsPath.BTN_SHIKIGAMI_DISPATCH)
    BTN_SECRET_ZONE = Template(AssetsPath.BTN_SECRET_ZONE)
    BTN_DEMON_SEAL = Template(AssetsPath.BTN_DEMON_SEAL)
    BTN_HERO_TRIAL = Template(AssetsPath.BTN_HERO_TRIAL)
    BTN_SIX_REALMS = Template(AssetsPath.BTN_SIX_REALMS)
    BTN_CONTRACT_REALM = Template(AssetsPath.BTN_CONTRACT_REALM)
    LABEL_MAIN_STORY = Template(AssetsPath.LABEL_MAIN_STORY, roi=(Point(1285, 165), Point(1495, 310)))
    OCR_CHALLENGE_TICKET = OcrTemplate(roi=(Point(660, 14), Point(835, 68)))
    OCR_REALM_TICKET = OcrTemplate(roi=(Point(885, 6), Point(1065, 74)))
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class SubScenes:
    """其余子界面的特征标签模板（懒加载，仅在实际使用对应场景时读取磁盘）。"""

    LABEL_SOUL_ZONE = Template(AssetsPath.LABEL_SOUL_ZONE, roi=(Point(120, 0), Point(345, 130)))
    LABEL_AWAKENING_ZONE = Template(AssetsPath.LABEL_AWAKENING_ZONE, roi=(Point(120, 0), Point(420, 110)))
    LABEL_REALM_RAID = Template(AssetsPath.LABEL_REALM_RAID, roi=(Point(645, 45), Point(945, 205)))
    LABEL_TOTEM_ZONE = Template(AssetsPath.LABEL_TOTEM_ZONE)
    LABEL_SHIKIGAMI_DISPATCH = Template(AssetsPath.LABEL_SHIKIGAMI_DISPATCH)
    LABEL_SECRET_ZONE = Template(
        AssetsPath.LABEL_SECRET_ZONE,
        roi=(Point(160, 15), Point(410, 110)),
    )
    LABEL_DEMON_SEAL = Template(AssetsPath.LABEL_DEMON_SEAL)
    LABEL_HERO_TRIAL = Template(AssetsPath.LABEL_HERO_TRIAL)
    LABEL_SIX_REALMS = Template(AssetsPath.LABEL_SIX_REALMS)
    LABEL_CONTRACT_REALM = Template(AssetsPath.LABEL_CONTRACT_REALM)
    LABEL_TOWN = Template(AssetsPath.LABEL_TOWN)
    LABEL_GUILD = Template(AssetsPath.LABEL_GUILD)
    LABEL_SHOP = Template(AssetsPath.LABEL_SHOP)
    LABEL_TEAM = Template(AssetsPath.LABEL_TEAM)
    LABEL_ONMYOJI_ARTS = Template(AssetsPath.LABEL_ONMYOJI_ARTS)
    LABEL_FRIENDS = Template(AssetsPath.LABEL_FRIENDS)
    LABEL_TALISMAN_PASS = Template(AssetsPath.LABEL_TALISMAN_PASS)
    LABEL_WAREHOUSE = Template(AssetsPath.LABEL_WAREHOUSE)
    LABEL_TRAVEL_INN = Template(AssetsPath.LABEL_TRAVEL_INN)
    LABEL_COLLECTION = Template(AssetsPath.LABEL_COLLECTION)
    LABEL_WANTED_QUESTS = Template(
        AssetsPath.LABEL_WANTED_QUESTS,
        roi=(Point(680, 45), Point(930, 130)),
    )
    LABEL_JIZO_STATUE = Template(AssetsPath.LABEL_JIZO_STATUE)
    LABEL_MAIL = Template(AssetsPath.LABEL_MAIL)
    LABEL_SHRINE = Template(AssetsPath.LABEL_SHRINE)
    LABEL_MEMORY_SCROLL = Template(AssetsPath.LABEL_MEMORY_SCROLL)
    LABEL_EVOKE_SHOP = Template(AssetsPath.LABEL_EVOKE_SHOP)


class ExplorationChapter:
    """探索章节弹窗/详情页。"""

    BTN_TEAM_UP = Template(AssetsPath.BTN_EXPLORE_TEAM_UP)
    BTN_ENTER = Template(AssetsPath.BTN_EXPLORE_ENTER, roi=(Point(1300, 680), Point(1530, 885)))
    OCR_CHAPTER_TITLE = OcrTemplate(roi=(Point(191, 5), Point(406, 68)))
    OCR_STAMINA = OcrTemplate(roi=(Point(950, 14), Point(1085, 60)))
    OCR_REALM_TICKET = OcrTemplate(roi=(Point(1148, 0), Point(1310, 90)))
    OCR_NORMAL = OcrTemplate(roi=(Point(88, 279), Point(177, 347)))
    OCR_HARD = OcrTemplate(roi=(Point(86, 386), Point(185, 447)))
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class ExplorationStage:
    """探索副本内走廊界面。"""

    LABEL_STAGE = Template(AssetsPath.LABEL_EXPLORE_STAGE, roi=(Point(1125, 765), Point(1335, 895)))
    ICON_BATTLE = Template(AssetsPath.ICON_EXPLORE_BATTLE)
    ICON_BOSS = Template(AssetsPath.ICON_EXPLORE_BOSS)
    ICON_CHEST = Template(AssetsPath.ICON_EXPLORE_CHEST)
    ICON_TEAM_UNLOCKED = Template(AssetsPath.ICON_EXPLORE_TEAM_UNLOCKED, roi=(Point(1055, 760), Point(1215, 895)))
    BTN_EXIT_CONFIRM = Template(AssetsPath.BTN_EXPLORE_EXIT_CONFIRM)
    BUFF_EXP = Template(AssetsPath.BUFF_EXPLORE_EXP)
    BUFF_COIN = Template(AssetsPath.BUFF_EXPLORE_COIN)
    BUFF_DROP = Template(AssetsPath.BUFF_EXPLORE_DROP)
    BTN_SHIKIGAMI_MINI = Template(AssetsPath.BTN_EXPLORE_SHIKIGAMI_MINI)
    BTN_TEAM_PRESET = Template(AssetsPath.BTN_EXPLORE_TEAM_PRESET)
    BTN_ONMYOJI_MINI = Template(AssetsPath.BTN_ONMYOJI_MINI)
    OCR_SAKURA_MOCHI = OcrTemplate(roi=(Point(914, 14), Point(1055, 58)))
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class SoulZone:
    """御魂副本（总览与具体副本层数选择页）。"""

    LABEL_SOUL_ZONE = Template(AssetsPath.LABEL_SOUL_ZONE, roi=(Point(120, 0), Point(345, 130)))
    BTN_TEAM_UP = Template(AssetsPath.BTN_SOUL_TEAM_UP)
    # 业原火无「组队」按钮，挑战按钮左移至 x≈1314，故 ROI 向左覆盖至 x=1260
    BTN_CHALLENGE = Template(AssetsPath.BTN_CHALLENGE, roi=(Point(1260, 685), Point(1600, 860)))
    BTN_SHIKIGAMI_MINI = Template(AssetsPath.BTN_SOUL_SHIKIGAMI_MINI)
    BTN_TEAM_PRESET = Template(AssetsPath.BTN_SOUL_TEAM_PRESET)
    ICON_TEAM_UNLOCKED = Template(AssetsPath.ICON_SOUL_TEAM_UNLOCKED, roi=(Point(820, 770), Point(960, 895)))
    BTN_ONMYOJI_MINI = Template(AssetsPath.BTN_ONMYOJI_MINI)
    OCR_STORAGE = OcrTemplate(roi=(Point(600, 0), Point(860, 85)))
    OCR_GOLDEN_SCALES = OcrTemplate(roi=(Point(900, 18), Point(1065, 68)))
    OCR_TICKET = OcrTemplate(roi=(Point(915, 20), Point(1025, 78)))
    OCR_OROCHI_CARD = OcrTemplate(roi=(Point(127, 168), Point(407, 599)))
    OCR_TAB_OROCHI = OcrTemplate(roi=(Point(35, 125), Point(82, 282)))
    OCR_TAB_SOUGENBI = OcrTemplate(roi=(Point(29, 328), Point(86, 459)))
    OCR_TAB_HIMIKO = OcrTemplate(roi=(Point(29, 531), Point(88, 655)))
    OCR_TAB_SEA = OcrTemplate(roi=(Point(33, 706), Point(81, 869)))
    # 左侧四个副本共用同一套层数/阵法槽位坐标
    OCR_STAGE_1 = OcrTemplate(roi=(Point(149, 125), Point(285, 200)))
    OCR_STAGE_2 = OcrTemplate(roi=(Point(155, 255), Point(287, 322)))
    OCR_STAGE_3 = OcrTemplate(roi=(Point(149, 385), Point(285, 455)))
    OCR_STAGE_4 = OcrTemplate(roi=(Point(155, 508), Point(268, 578)))
    OCR_STAGE_BOTTOM = OcrTemplate(roi=(Point(153, 772), Point(266, 852)))
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class AwakeningZone:
    """觉醒材料副本（觉醒之塔总览与觉醒材料层数选择页）。"""

    LABEL_AWAKENING_ZONE = Template(AssetsPath.LABEL_AWAKENING_ZONE, roi=(Point(120, 0), Point(420, 110)))
    LABEL_AWAKENING_DETAIL = Template(AssetsPath.LABEL_AWAKENING_DETAIL, roi=(Point(120, 0), Point(420, 110)))
    OCR_MATERIAL_HIGH = OcrTemplate(roi=(Point(785, 10), Point(858, 70)))
    OCR_MATERIAL_MID = OcrTemplate(roi=(Point(985, 14), Point(1075, 66)))
    OCR_MATERIAL_LOW = OcrTemplate(roi=(Point(1185, 14), Point(1285, 66)))
    OCR_STAMINA = OcrTemplate(roi=(Point(1120, 72), Point(1325, 135)))
    BTN_TEAM_UP = Template(AssetsPath.BTN_SOUL_TEAM_UP)
    BTN_CHALLENGE = SoulZone.BTN_CHALLENGE
    BTN_TEAM_PRESET = SoulZone.BTN_TEAM_PRESET
    ICON_TEAM_UNLOCKED = SoulZone.ICON_TEAM_UNLOCKED
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class WantedQuests:
    """悬赏封印主界面与悬赏详情弹窗。"""

    LABEL_WANTED_QUESTS = SubScenes.LABEL_WANTED_QUESTS
    LABEL_WANTED_DETAIL = Template(
        AssetsPath.LABEL_WANTED_DETAIL,
        roi=(Point(770, 185), Point(990, 265)),
    )
    BTN_GO = Template(
        AssetsPath.BTN_WANTED_GO,
        roi=(Point(1300, 320), Point(1465, 725)),
    )
    BTN_CLOSE = Template(AssetsPath.BTN_REALM_CLOSE)


class SecretZone:
    """秘闻副本总览与具体秘闻层数详情页。"""

    LABEL_SECRET_ZONE = SubScenes.LABEL_SECRET_ZONE
    BTN_ENTER = Template(
        AssetsPath.BTN_SECRET_ZONE_ENTER,
        roi=(Point(1390, 715), Point(1595, 895)),
    )
    LABEL_DETAIL = Template(
        AssetsPath.LABEL_SECRET_ZONE_DETAIL,
        roi=(Point(1425, 315), Point(1520, 495)),
    )
    BTN_CHALLENGE = Template(
        AssetsPath.BTN_SECRET_ZONE_CHALLENGE,
        roi=(Point(1290, 675), Point(1485, 855)),
    )
    BTN_CLOSE = Template(AssetsPath.BTN_REALM_CLOSE)
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class ShikigamiChallenge:
    """探索章节内的式神挑战（式神碎片）页。"""

    BTN_CHALLENGE = Template(
        AssetsPath.BTN_SHIKIGAMI_CHALLENGE,
        roi=(Point(1300, 690), Point(1525, 865)),
    )
    OCR_TICKET = OcrTemplate(roi=(Point(755, 10), Point(865, 65)))
    BTN_RETURN = Template(AssetsPath.BTN_RETURN)


class RealmRaid:
    """结界突破主界面与进攻弹窗。"""

    LABEL_REALM_RAID = Template(AssetsPath.LABEL_REALM_RAID, roi=(Point(645, 45), Point(945, 205)))
    BTN_CLOSE = Template(AssetsPath.BTN_REALM_CLOSE)
    ICON_BROKEN = Template(AssetsPath.ICON_REALM_BROKEN)
    ICON_REWARD = Template(AssetsPath.ICON_REALM_REWARD)
    BTN_REFRESH = Template(AssetsPath.BTN_REALM_REFRESH)
    BTN_ATTACK = Template(AssetsPath.BTN_REALM_ATTACK)
    BTN_SHIKIGAMI_MINI = Template(AssetsPath.BTN_REALM_SHIKIGAMI_MINI)
    ICON_TEAM_UNLOCKED = Template(AssetsPath.ICON_REALM_TEAM_UNLOCKED, roi=(Point(965, 670), Point(1130, 825)))
    OCR_TICKET = OcrTemplate(roi=(Point(1395, 0), Point(1585, 80)))
    OCR_REFRESH_TEXT = OcrTemplate(roi=(Point(1200, 708), Point(1425, 790)))
    OCR_REWARD_CONTINUE = OcrTemplate(roi=(Point(640, 830), Point(960, 895)))


class Battle:
    """战斗准备与战斗进行界面（所有战斗共用）。"""

    BTN_PREPARE = Template(AssetsPath.BTN_BATTLE_PREPARE, roi=(Point(1350, 635), Point(1595, 840)))
    OCR_PREPARE = OcrTemplate(roi=(Point(1407, 677), Point(1537, 779)))
    OCR_SPEED = OcrTemplate(roi=(Point(134, 743), Point(188, 792)))
    OCR_AUTO = OcrTemplate(roi=(Point(30, 790), Point(125, 870)))
    ICON_REWARD_REALM_TICKET = Template(AssetsPath.ICON_REWARD_REALM_TICKET)
    BTN_RETRY_CANCEL = Template(AssetsPath.BTN_BATTLE_RETRY_CANCEL, roi=(Point(495, 460), Point(820, 640)))
    LABEL_DEFEAT = Template(AssetsPath.LABEL_BATTLE_DEFEAT, roi=(Point(475, 140), Point(700, 360)))


class Mail:
    """邮箱弹窗、通用奖励弹窗与万华牌开卡界面。"""

    ICON_MAIL = Template(AssetsPath.ICON_MAIL)
    LABEL_MAIL = Template(AssetsPath.LABEL_MAILBOX_TITLE, roi=(Point(690, 20), Point(910, 175)))
    BTN_CLAIM_ALL = Template(AssetsPath.BTN_MAIL_CLAIM_ALL)
    BTN_READ_ALL = Template(AssetsPath.BTN_MAIL_READ_ALL, roi=(Point(180, 720), Point(440, 830)))
    BTN_CLOSE = Template(AssetsPath.BTN_MAIL_CLOSE)
    LABEL_REWARD_POPUP = Template(AssetsPath.LABEL_REWARD_POPUP)
    BTN_WANHUA_SKIP = Template(AssetsPath.BTN_WANHUA_SKIP)
    LABEL_WANHUA_RESULT = Template(AssetsPath.LABEL_WANHUA_RESULT)
    BTN_WANHUA_CLOSE = Template(AssetsPath.BTN_WANHUA_CLOSE)
