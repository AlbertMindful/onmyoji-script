import enum


class Scene(enum.Enum):
    # 核心主干
    TITLE_SCREEN = enum.auto()
    COURTYARD = enum.auto()
    EVOKE_ROOM = enum.auto()
    SHIKIGAMI_RECORDS = enum.auto()
    EXPLORATION_MAP = enum.auto()

    # 庭院直达子界面
    TOWN = enum.auto()
    WANTED_QUESTS = enum.auto()
    WANTED_QUESTS_DETAIL = enum.auto()
    JIZO_STATUE = enum.auto()
    MAIL = enum.auto()

    # 庭院底部卷轴子界面
    ONMYOJI_ARTS = enum.auto()
    FRIENDS = enum.auto()
    TALISMAN_PASS = enum.auto()
    SHOP = enum.auto()
    GUILD = enum.auto()
    TEAM = enum.auto()
    WAREHOUSE = enum.auto()
    TRAVEL_INN = enum.auto()
    COLLECTION = enum.auto()

    # 召唤屋子界面
    SHRINE = enum.auto()
    MEMORY_SCROLL = enum.auto()
    EVOKE_SHOP = enum.auto()

    # 探索地图子界面
    AWAKENING_ZONE = enum.auto()
    AWAKENING_ZONE_DETAIL = enum.auto()
    SOUL_ZONE = enum.auto()
    SOUL_ZONE_DETAIL = enum.auto()
    REALM_RAID = enum.auto()
    TOTEM_ZONE = enum.auto()
    SHIKIGAMI_DISPATCH = enum.auto()
    SECRET_ZONE = enum.auto()
    SECRET_ZONE_DETAIL = enum.auto()
    DEMON_SEAL = enum.auto()
    HERO_TRIAL = enum.auto()
    SIX_REALMS = enum.auto()
    CONTRACT_REALM = enum.auto()

    # 探索章节 & 副本内
    EXPLORATION_CHAPTER = enum.auto()
    EXPLORATION_STAGE = enum.auto()
    SHIKIGAMI_CHALLENGE = enum.auto()

    # 战斗流程
    BATTLE_PREPARE = enum.auto()
    BATTLE_RUNNING = enum.auto()
    BATTLE_DEFEAT = enum.auto()

    # 式神录子界面
    SHIKIGAMI_PRESET = enum.auto()

    UNKNOWN = enum.auto()


class SceneElement(enum.Enum):
    # 通用
    BTN_RETURN = enum.auto()
    BTN_ONMYOJI_MINI = enum.auto()
    OCR_STAMINA = enum.auto()
    LABEL_RECONNECTING = enum.auto()

    # 启动页
    BTN_START = enum.auto()

    # 庭院
    SCROLL_COLLAPSED = enum.auto()
    SCROLL_EXPANDED = enum.auto()
    BTN_SHIKIGAMI_RECORDS = enum.auto()
    BTN_ONMYOJI = enum.auto()
    BTN_FRIENDS = enum.auto()
    BTN_TALISMAN_PASS = enum.auto()
    BTN_SHOP = enum.auto()
    BTN_GUILD = enum.auto()
    BTN_TEAM = enum.auto()
    BTN_WAREHOUSE = enum.auto()
    BTN_TRAVEL_INN = enum.auto()
    BTN_COLLECTION = enum.auto()
    BTN_EVOKE = enum.auto()
    BTN_EXPLORATION = enum.auto()
    BTN_DAILY_TASKS = enum.auto()
    BTN_WANTED_QUESTS = enum.auto()
    BTN_JIZO_STATUE = enum.auto()
    BTN_TOWN = enum.auto()
    BTN_ACTIVITY_DRAWER = enum.auto()
    BTN_DAILY_GIFT = enum.auto()
    BTN_MAIL = enum.auto()
    BTN_SAKURA_MENU = enum.auto()
    BTN_CHAT = enum.auto()

    # 召唤屋
    LABEL_EVOKE = enum.auto()
    BTN_SHRINE = enum.auto()
    BTN_MEMORY_SCROLL = enum.auto()
    STORE_EVOKE = enum.auto()

    # 式神录
    LABEL_SHIKIGAMI_RECORDS = enum.auto()
    LABEL_MY_SHIKIGAMI = enum.auto()
    LABEL_PRESET = enum.auto()
    LABEL_PRESET_PANEL = enum.auto()
    BTN_PRESET_EQUIP = enum.auto()
    BTN_SHIKIGAMI_SEARCH = enum.auto()
    BTN_SHIKIGAMI_FILTER = enum.auto()

    # 探索地图
    BTN_EVO_MATERIALS = enum.auto()
    BTN_SOUL_ZONE = enum.auto()
    BTN_REALM_RAID = enum.auto()
    BTN_TOTEM_ZONE = enum.auto()
    BTN_SHIKIGAMI_DISPATCH = enum.auto()
    BTN_SECRET_ZONE = enum.auto()
    BTN_DEMON_SEAL = enum.auto()
    BTN_HERO_TRIAL = enum.auto()
    BTN_SIX_REALMS = enum.auto()
    BTN_CONTRACT_REALM = enum.auto()
    LABEL_MAIN_STORY = enum.auto()
    OCR_EXPLORE_CHALLENGE_TICKET = enum.auto()
    OCR_EXPLORE_MAP_REALM_TICKET = enum.auto()

    # 子界面特征标签（按需准备素材）
    LABEL_SOUL_ZONE = enum.auto()
    LABEL_AWAKENING_ZONE = enum.auto()
    LABEL_AWAKENING_DETAIL = enum.auto()
    LABEL_REALM_RAID = enum.auto()
    LABEL_TOTEM_ZONE = enum.auto()
    LABEL_SHIKIGAMI_DISPATCH = enum.auto()
    LABEL_SECRET_ZONE = enum.auto()
    LABEL_DEMON_SEAL = enum.auto()
    LABEL_HERO_TRIAL = enum.auto()
    LABEL_SIX_REALMS = enum.auto()
    LABEL_CONTRACT_REALM = enum.auto()
    LABEL_TOWN = enum.auto()
    LABEL_GUILD = enum.auto()
    LABEL_SHOP = enum.auto()
    LABEL_TEAM = enum.auto()
    LABEL_ONMYOJI_ARTS = enum.auto()
    LABEL_FRIENDS = enum.auto()
    LABEL_TALISMAN_PASS = enum.auto()
    LABEL_WAREHOUSE = enum.auto()
    LABEL_TRAVEL_INN = enum.auto()
    LABEL_COLLECTION = enum.auto()
    LABEL_WANTED_QUESTS = enum.auto()
    LABEL_JIZO_STATUE = enum.auto()
    LABEL_MAIL = enum.auto()
    LABEL_SHRINE = enum.auto()
    LABEL_MEMORY_SCROLL = enum.auto()
    LABEL_EVOKE_SHOP = enum.auto()

    # 探索章节 & 探索副本内
    BTN_EXPLORE_TEAM_UP = enum.auto()
    BTN_EXPLORE_ENTER = enum.auto()
    BTN_EXPLORE_EXIT_CONFIRM = enum.auto()
    BTN_EXPLORE_SHIKIGAMI_MINI = enum.auto()
    BTN_EXPLORE_TEAM_PRESET = enum.auto()
    LABEL_EXPLORE_STAGE = enum.auto()
    ICON_EXPLORE_BATTLE = enum.auto()
    ICON_EXPLORE_BOSS = enum.auto()
    ICON_EXPLORE_CHEST = enum.auto()
    ICON_EXPLORE_TEAM_UNLOCKED = enum.auto()
    BUFF_EXPLORE_EXP = enum.auto()
    BUFF_EXPLORE_COIN = enum.auto()
    BUFF_EXPLORE_DROP = enum.auto()
    OCR_EXPLORE_CHAPTER_TITLE = enum.auto()
    OCR_EXPLORE_CHAPTER_STAMINA = enum.auto()
    OCR_EXPLORE_REALM_TICKET = enum.auto()
    OCR_EXPLORE_NORMAL = enum.auto()
    OCR_EXPLORE_HARD = enum.auto()
    OCR_EXPLORE_SAKURA_MOCHI = enum.auto()

    # 御魂副本
    BTN_SOUL_TEAM_UP = enum.auto()
    BTN_CHALLENGE = enum.auto()
    BTN_SOUL_SHIKIGAMI_MINI = enum.auto()
    BTN_SOUL_TEAM_PRESET = enum.auto()
    ICON_SOUL_TEAM_UNLOCKED = enum.auto()
    OCR_SOUL_STORAGE = enum.auto()
    OCR_SOUL_GOLDEN_SCALES = enum.auto()
    OCR_SOUL_TICKET = enum.auto()
    OCR_SOUL_OROCHI_CARD = enum.auto()
    OCR_SOUL_TAB_OROCHI = enum.auto()
    OCR_SOUL_TAB_SOUGENBI = enum.auto()
    OCR_SOUL_TAB_HIMIKO = enum.auto()
    OCR_SOUL_TAB_SEA = enum.auto()
    OCR_SOUL_STAGE_1 = enum.auto()
    OCR_SOUL_STAGE_2 = enum.auto()
    OCR_SOUL_STAGE_3 = enum.auto()
    OCR_SOUL_STAGE_4 = enum.auto()
    OCR_SOUL_STAGE_BOTTOM = enum.auto()

    # 觉醒材料副本
    OCR_AWAKENING_MATERIAL_HIGH = enum.auto()
    OCR_AWAKENING_MATERIAL_MID = enum.auto()
    OCR_AWAKENING_MATERIAL_LOW = enum.auto()
    OCR_AWAKENING_STAMINA = enum.auto()

    # 悬赏封印
    LABEL_WANTED_DETAIL = enum.auto()
    BTN_WANTED_GO = enum.auto()

    # 秘闻副本
    BTN_SECRET_ZONE_ENTER = enum.auto()
    LABEL_SECRET_ZONE_DETAIL = enum.auto()
    BTN_SECRET_ZONE_CHALLENGE = enum.auto()

    # 式神挑战（式神碎片）
    BTN_SHIKIGAMI_CHALLENGE = enum.auto()
    OCR_SHIKIGAMI_CHALLENGE_TICKET = enum.auto()

    # 结界突破
    BTN_REALM_CLOSE = enum.auto()
    ICON_REALM_BROKEN = enum.auto()
    ICON_REALM_REWARD = enum.auto()
    BTN_REALM_REFRESH = enum.auto()
    BTN_REALM_ATTACK = enum.auto()
    BTN_REALM_SHIKIGAMI_MINI = enum.auto()
    ICON_REALM_TEAM_UNLOCKED = enum.auto()
    OCR_REALM_RAID_TICKET = enum.auto()
    OCR_REALM_REFRESH_TEXT = enum.auto()
    OCR_REALM_REWARD_CONTINUE = enum.auto()

    # 战斗
    BTN_BATTLE_PREPARE = enum.auto()
    OCR_BATTLE_PREPARE = enum.auto()
    OCR_BATTLE_SPEED = enum.auto()
    OCR_BATTLE_AUTO = enum.auto()
    ICON_REWARD_REALM_TICKET = enum.auto()
    BTN_BATTLE_RETRY_CANCEL = enum.auto()
    LABEL_BATTLE_DEFEAT = enum.auto()

    # 邮箱与万华牌
    ICON_MAIL = enum.auto()
    BTN_MAIL_CLAIM_ALL = enum.auto()
    BTN_MAIL_READ_ALL = enum.auto()
    BTN_MAIL_CLOSE = enum.auto()
    LABEL_REWARD_POPUP = enum.auto()
    BTN_WANHUA_SKIP = enum.auto()
    LABEL_WANHUA_RESULT = enum.auto()
    BTN_WANHUA_CLOSE = enum.auto()
