(() => {
  const TOKEN_KEY = "onmyoji_gui_token";
  const LOOK_KEY = "onmyoji_gui_look";
  const VIM_KEY = "onmyoji_gui_vim";
  const PRESETS_KEY = "onmyoji_gui_presets";
  const EDITOR_FONT_KEY = "onmyoji_gui_editor_font";
  const EDITOR_SIZE_KEY = "onmyoji_gui_editor_size";
  const SEEN_TEMPLATE_KEY = "onmyoji_gui_seen_template";

  const EDITOR_FONTS = {
    jetbrains: '"JetBrains Mono", "JetBrainsMono Nerd Font", "JetBrainsMono NF", "Cascadia Code", "SF Mono", Menlo, monospace',
    sfmono: '"SF Mono", ui-monospace, Menlo, monospace',
    menlo: 'Menlo, Monaco, Consolas, monospace',
    firacode: '"Fira Code", "FiraCode Nerd Font", "FiraCode NF", "Cascadia Code", "SF Mono", monospace',
    monaco: 'Monaco, Menlo, Consolas, monospace',
  };

  const LOOKS = {
    glacier: { label: "冰川晴空", scheme: "light", themeColor: "#9fd0f6" },
    aurora: { label: "极光深海", scheme: "dark", themeColor: "#091c30" },
    sakura: { label: "绯樱晴光", scheme: "light", themeColor: "#fbd0de" },
    "pure-light": { label: "纯净素白", scheme: "light", themeColor: "#f5f7fa" },
    "pure-dark": { label: "曜石纯黑", scheme: "dark", themeColor: "#090a0d" },
  };
  const LOOK_ORDER = ["glacier", "aurora", "sakura", "pure-light", "pure-dark"];
  const LEGACY_LOOK_MAP = {
    sky: "glacier",
    seiran: "glacier",
    mint: "glacier",
    night: "aurora",
    heian: "aurora",
    twilight: "aurora",
    moonlit: "aurora",
    light: "pure-light",
    washi: "pure-light",
    dark: "pure-dark",
    sumi: "pure-dark",
  };

  const DEFAULT_SOUL_DUNGEONS = [
    {
      value: "八岐大蛇",
      label: "八岐大蛇",
      default_stage: "悲鸣",
      stages: [
        "壹层", "贰层", "叁层", "肆层", "伍层", "陆层", "柒层", "捌层", "玖层", "拾层", "悲鸣", "神罚",
      ].map((s) => ({ label: s, value: s })),
    },
    { value: "业原火", label: "业原火", default_stage: "痴之阵", stages: ["贪之阵", "嗔之阵", "痴之阵"].map((s) => ({ label: s, value: s })) },
    { value: "日轮之陨", label: "日轮之陨", default_stage: "参层", stages: ["壹层", "贰层", "参层"].map((s) => ({ label: s, value: s })) },
    { value: "永生之海", label: "永生之海", default_stage: "肆层", stages: ["壹层", "贰层", "叁层", "肆层"].map((s) => ({ label: s, value: s })) },
  ];

  const DEFAULT_AWAKENING_STAGES = [
    "壹层", "贰层", "叁层", "肆层", "伍层", "陆层", "柒层", "捌层", "玖层", "拾层",
  ].map((s) => ({ label: s, value: s }));

  const ICONS = {
    exploration: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg>',
    realm_raid: '<svg viewBox="0 0 24 24"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
    soul_zone: '<svg viewBox="0 0 24 24"><path d="M12 2c2.5 3.5 6 6.5 6 11a6 6 0 1 1-12 0c0-2.5 1.2-4.8 3-6.8.2 1.8 1.2 2.8 2 3.2C11.2 6.8 11.4 4.2 12 2z"/></svg>',
    awakening_zone: '<svg viewBox="0 0 24 24"><polygon points="12 2 15 9 22 12 15 15 12 22 9 15 2 12 9 9 12 2"/></svg>',
    wanted_quests: '<svg viewBox="0 0 24 24"><path d="M8 2h8l4 4v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z"/><line x1="8" y1="10" x2="16" y2="10"/><line x1="8" y1="14" x2="14" y2="14"/></svg>',
    secret_zone: '<svg viewBox="0 0 24 24"><path d="M4 20h16"/><path d="M6 20V8l6-4 6 4v12"/><path d="M10 20v-6h4v6"/></svg>',
    shikigami_challenge: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.5"/></svg>',
    equip_souls: '<svg viewBox="0 0 24 24"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>',
    custom_script: '<svg viewBox="0 0 24 24"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
    chevron: '<svg viewBox="0 0 24 24"><polyline points="9 18 15 12 9 6"/></svg>',
  };

  const TASK_CATALOG = [
    {
      type: "exploration",
      group: "daily",
      label: "探索副本",
      defaults: { difficulty: "困难", max_chapters: 2, max_stamina_consume: null, target_buffs: [], preset_team: "", bonuses: [], stop_on_realm_tickets_full: true },
      format: (c) => `${c.difficulty || "困难"} · ${Number(c.max_chapters || 0) === 0 ? "不限轮数" : `${c.max_chapters}轮`}${c.preset_team ? ` · ${c.preset_team}` : ""}`,
    },
    {
      type: "realm_raid",
      group: "daily",
      label: "结界突破",
      defaults: { max_rounds: 0, max_attempts_per_target: 2, min_tickets: 1, refresh_on_target_failed: true, preset_team: "", bonuses: [] },
      format: (c) => `${Number(c.max_rounds || 0) === 0 ? "清光突破券" : `${c.max_rounds}轮`}${c.preset_team ? ` · ${c.preset_team}` : ""}`,
    },
    {
      type: "soul_zone",
      group: "daily",
      label: "御魂副本",
      defaults: { dungeon: "八岐大蛇", stage: "悲鸣", max_battles: 20, max_stamina_consume: null, preset_team: "", bonuses: [], stop_on_storage_full: true },
      format: (c) => `${c.dungeon || "八岐大蛇"}·${c.stage || "悲鸣"} · ${Number(c.max_battles || 0) === 0 ? "不限" : `${c.max_battles}场`}`,
    },
    {
      type: "awakening_zone",
      group: "daily",
      label: "觉醒材料",
      defaults: { dungeon: "火麒麟", stage: "拾层", max_battles: 20, max_stamina_consume: null, preset_team: "", bonuses: [] },
      format: (c) => `${c.dungeon || "火麒麟"}·${c.stage || "拾层"} · ${Number(c.max_battles || 0) === 0 ? "不限" : `${c.max_battles}场`}`,
    },
    {
      type: "wanted_quests",
      group: "daily",
      label: "悬赏封印",
      defaults: { max_bounties: 4, max_battles: 0, preset_team: "", skip_demon_seal: true, allow_challenge_ticket: true },
      format: (c) => `最多 ${c.max_bounties ?? 4} 项${c.skip_demon_seal === false ? "" : " · 跳过妖气"}`,
    },
    {
      type: "secret_zone",
      group: "other",
      label: "秘闻副本",
      defaults: { zone_name: "", stage: "", max_battles: 10, preset_team: "", stop_on_defeat: true },
      format: (c) => `${c.zone_name || "每周秘闻"}${c.stage ? `·${c.stage}` : ""} · ${Number(c.max_battles || 0) === 0 ? "不限" : `${c.max_battles}次`}`,
    },
    {
      type: "shikigami_challenge",
      group: "other",
      label: "式神挑战",
      defaults: { chapter_name: "", shikigami_name: "", max_battles: 1, preset_team: "" },
      format: (c) => `${c.shikigami_name || "当前式神"} · ${c.max_battles ?? 1}次`,
    },
    {
      type: "equip_souls",
      group: "other",
      label: "装备御魂",
      defaults: { group_name: "", team_name: "" },
      format: (c) => (c.team_name ? `${c.group_name ? `${c.group_name}/` : ""}${c.team_name}` : "点右侧设置阵容"),
    },
  ];

  const TASK_BY_TYPE = Object.fromEntries(TASK_CATALOG.map((t) => [t.type, t]));

  const state = {
    token: "",
    look: "glacier",
    overviewTab: "all",
    snapshot: null,
    lastQueueRenderKey: "",
    lastGridRenderKey: "",
    meta: {
      soul_dungeons: DEFAULT_SOUL_DUNGEONS,
      awakening_stages: DEFAULT_AWAKENING_STAGES,
      script_api_docs: "",
      hover_docs: {},
      log_file: "",
    },
    presets: {},
    scripts: [],
    defaultTemplate: "",
    selectedScript: null,
    isNewScript: false,
    modalTaskType: null,
    modalEditIndex: null,
    logs: [],
    diagnostics: [],
    hoverTimer: null,
    hoverKey: "",
    sse: null,
    reconnectTimer: null,
    toastTimer: null,
    validateTimer: null,
    validateSeq: 0,
    completeTimer: null,
    completeSeq: 0,
    completions: {
      open: false,
      items: [],
      startCol: 0,
      activeIndex: 0,
    },
    search: {
      query: "",
      forward: true,
      matches: [],
      activeIndex: -1,
    },
    cmdBar: {
      open: false,
      prefix: ":",
      history: [],
      historyIndex: -1,
    },
    vim: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg) {
    const el = $("#toast");
    $("#toast-text").textContent = msg;
    el.classList.remove("hidden");
    el.style.animation = "none";
    void el.offsetWidth;
    el.style.animation = "";
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 2500);
  }

  function loadPresets() {
    try {
      state.presets = JSON.parse(localStorage.getItem(PRESETS_KEY) || "{}") || {};
    } catch {
      state.presets = {};
    }
  }

  function savePreset(taskType, config) {
    state.presets[taskType] = Object.assign({}, config);
    try {
      localStorage.setItem(PRESETS_KEY, JSON.stringify(state.presets));
    } catch {}
  }

  function getTaskPreset(taskType) {
    const def = TASK_BY_TYPE[taskType]?.defaults || {};
    return Object.assign({}, def, state.presets[taskType] || {});
  }

  function initToken() {
    const params = new URLSearchParams(window.location.search);
    const urlToken = params.get("token");
    if (urlToken) {
      localStorage.setItem(TOKEN_KEY, urlToken.trim());
      params.delete("token");
      const clean = params.toString();
      const nextUrl = window.location.pathname + (clean ? `?${clean}` : "");
      window.history.replaceState({}, "", nextUrl);
    }
    state.token = localStorage.getItem(TOKEN_KEY) || "";
  }

  function applyLook(lookKey) {
    const mapped = LEGACY_LOOK_MAP[lookKey] || lookKey;
    const key = LOOKS[mapped] ? mapped : "glacier";
    const meta = LOOKS[key];
    state.look = key;
    document.documentElement.setAttribute("data-look", key);
    document.documentElement.setAttribute("data-scheme", meta.scheme);
    localStorage.setItem(LOOK_KEY, key);
    const themeMeta = document.querySelector('meta[name="theme-color"]');
    if (themeMeta) themeMeta.setAttribute("content", meta.themeColor);
    const label = $("#look-label");
    if (label) label.textContent = meta.label;
    $$(".look-option[data-look-set]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.lookSet === key);
    });
  }

  async function apiFetch(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (state.token) headers["Authorization"] = `Bearer ${state.token}`;
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, { ...options, headers });
    if (resp.status === 401) {
      openModal("modal-auth");
      throw new Error("需要有效的远程配对令牌");
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `请求失败 (${resp.status})`);
    return data;
  }

  function openModal(id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove("hidden");
  }

  function closeModal(id) {
    const el = document.getElementById(id);
    if (el) el.classList.add("hidden");
  }

  // ------------------------------------------------------------------
  // 导航与分段器定位
  // ------------------------------------------------------------------
  function syncNavIndicator() {
    const indicator = $("#nav-indicator");
    const active = $(".nav-item.active");
    if (!indicator || !active) return;
    indicator.style.transform = `translateY(${active.offsetTop}px)`;
    indicator.style.height = `${active.offsetHeight}px`;
  }

  function syncRhythmThumb(profile) {
    const thumb = $("#seg-thumb");
    if (!thumb) return;
    const idxMap = { light: 0, auto: 1, medium: 1, event: 2, heavy: 2 };
    const idx = idxMap[profile] ?? 1;
    thumb.style.transform = `translateX(${idx * 100}%)`;
  }

  function switchView(viewName) {
    $$(".view").forEach((v) => v.classList.remove("active"));
    const target = document.getElementById(`view-${viewName}`);
    if (target) target.classList.add("active");

    const navView = viewName === "nl" ? "scripts" : viewName;
    $$(".nav-item[data-view]").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.view === navView)
    );
    $$(".mobile-tab[data-view]").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.view === navView)
    );
    syncNavIndicator();

    if (viewName === "scripts") {
      loadScripts();
    } else if (viewName === "logs") {
      loadLogs();
    }
  }

  function switchOverviewTab(tab) {
    state.overviewTab = tab;
    $$(".pill-tab[data-overview-tab]").forEach((btn) => {
      const active = btn.dataset.overviewTab === tab;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("#panel-all-tasks").classList.toggle("active", tab === "all");
    $("#panel-selected-tasks").classList.toggle("active", tab === "selected");
  }

  // ------------------------------------------------------------------
  // 实时状态渲染
  // ------------------------------------------------------------------
  function renderState(snap) {
    state.snapshot = snap;
    const progress = snap.progress_text || "等待启动";
    const isResting =
      snap.is_running &&
      (progress.includes("休眠") ||
        progress.includes("休息") ||
        progress.includes("离线"));

    const pill = $("#status-pill");
    const pillClass = isResting ? "resting" : snap.run_state || "idle";
    pill.className = `status-pill ${pillClass}`;
    const stateLabel = isResting
      ? "托管休整"
      : snap.run_state === "running" && snap.attention_state
      ? `${snap.run_state_label} · ${snap.attention_state}`
      : snap.run_state_label || "待机";
    $("#status-pill-text").textContent = stateLabel;

    const hero = $("#hero-card");
    hero.className = `glass-panel telemetry-bar state-${pillClass}`;
    $("#hero-scene").textContent = `场景 · ${snap.current_scene || "—"}`;
    $("#hero-reason").textContent = `上次停止 · ${snap.last_stop_reason || "—"}`;
    $("#hero-progress").textContent = progress;
    $("#hero-task").textContent = snap.current_task_name
      ? `当前任务：${snap.current_task_name} (${Math.min(snap.current_index + 1, snap.total_tasks)}/${snap.total_tasks})`
      : "当前任务：—";

    $("#metric-elapsed").textContent = snap.elapsed_display || "00:00:00";
    const wins = snap.total_wins || 0;
    const losses = snap.total_losses || 0;
    $("#metric-battles").textContent =
      wins > 0 || losses > 0
        ? `${snap.total_battles || 0} (胜${wins}/负${losses})`
        : String(snap.total_battles || 0);
    $("#metric-stamina").textContent = snap.stamina_display || "—";
    $("#metric-eta").textContent = snap.stamina_eta || "—";
    $("#metric-tickets").textContent =
      snap.realm_tickets !== null && snap.realm_tickets !== undefined
        ? String(snap.realm_tickets)
        : "—";

    $$(".seg-btn[data-profile]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.profile === snap.schedule_profile);
    });
    syncRhythmThumb(snap.schedule_profile);

    const startStopBtn = $("#btn-start-stop");
    const startStopIcon = startStopBtn.querySelector(".btn-icon");
    const startStopLabel = $("#btn-start-stop-label");
    if (snap.run_state === "stopping") {
      startStopBtn.className = "danger-pill";
      startStopBtn.disabled = true;
      startStopIcon.textContent = "…";
      startStopLabel.textContent = "正在停止";
    } else if (snap.is_running) {
      startStopBtn.className = "danger-pill";
      startStopBtn.disabled = false;
      startStopIcon.textContent = "■";
      startStopLabel.textContent = "停止";
    } else {
      startStopBtn.className = "primary-pill";
      startStopBtn.disabled = false;
      startStopIcon.textContent = "▶";
      startStopLabel.textContent = "运行";
    }

    const pauseBtn = $("#btn-pause");
    pauseBtn.disabled = !snap.is_running;
    pauseBtn.textContent = snap.is_paused ? "继续" : "暂停";

    const chk = $("#chk-return-courtyard");
    chk.checked = Boolean(snap.return_to_courtyard);
    chk.disabled = snap.is_running;

    const tasks = snap.tasks || [];
    $("#queue-count-pill").textContent = String(tasks.length);
    $("#btn-clear-queue").disabled = snap.is_running || tasks.length === 0;

    renderTaskGrids(tasks, snap.is_running);
    renderQueue(tasks, snap.is_running);
  }

  // ------------------------------------------------------------------
  // 三列 Liquid Glass 任务磁贴网格（点卡片勾选，点 > 改参数）
  // ------------------------------------------------------------------
  function buildTaskTile({ iconHtml, title, desc, selectedCount, onToggle, onConfigure, contextItems }) {
    const tile = document.createElement("div");
    tile.className = `task-tile${selectedCount > 0 ? " selected" : ""}`;
    tile.setAttribute("role", "button");
    tile.setAttribute("tabindex", "0");

    const disc = document.createElement("div");
    disc.className = "tile-icon-disc";
    disc.innerHTML = `${iconHtml}<span class="tile-check" aria-hidden="true">✓</span>`;

    const body = document.createElement("div");
    body.className = "tile-body";

    const titleRow = document.createElement("div");
    titleRow.className = "tile-title-row";
    const titleEl = document.createElement("div");
    titleEl.className = "tile-title";
    titleEl.textContent = title;
    titleRow.append(titleEl);
    if (selectedCount > 1) {
      const badge = document.createElement("span");
      badge.className = "tile-count-badge mono";
      badge.textContent = `×${selectedCount}`;
      titleRow.append(badge);
    }

    const descEl = document.createElement("div");
    descEl.className = "tile-desc";
    descEl.textContent = desc;

    body.append(titleRow, descEl);

    const chev = document.createElement("button");
    chev.type = "button";
    chev.className = "tile-chevron";
    chev.title = "配置";
    chev.innerHTML = ICONS.chevron;
    chev.addEventListener("click", (ev) => {
      ev.stopPropagation();
      onConfigure();
    });

    tile.addEventListener("click", onToggle);
    tile.addEventListener("contextmenu", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      const menuItems =
        Array.isArray(contextItems) && contextItems.length
          ? contextItems
          : [{ label: "配置", onSelect: onConfigure }];
      openContextMenu(ev.clientX, ev.clientY, menuItems, tile);
    });
    tile.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        onToggle();
      }
    });

    tile.append(disc, body, chev);
    return tile;
  }

  function buildGridRenderKey(queuedTasks, isRunning) {
    return JSON.stringify({
      isRunning: Boolean(isRunning),
      presets: state.presets,
      scripts: state.scripts.map((s) => [s.name, s.code]),
      tasks: queuedTasks.map((t) => [t.task_type, t.summary, t.config]),
    });
  }

  function renderTaskGrids(queuedTasks, isRunning) {
    const dailyGrid = $("#grid-daily-tasks");
    const otherGrid = $("#grid-other-tasks");
    const scriptGrid = $("#grid-script-tasks");
    if (!dailyGrid || !otherGrid || !scriptGrid) return;

    const renderKey = buildGridRenderKey(queuedTasks, isRunning);
    if (renderKey === state.lastGridRenderKey) return;
    state.lastGridRenderKey = renderKey;

    dailyGrid.innerHTML = "";
    otherGrid.innerHTML = "";
    scriptGrid.innerHTML = "";

    TASK_CATALOG.forEach((item) => {
      const matches = [];
      queuedTasks.forEach((t, idx) => {
        if (t.task_type === item.type) matches.push({ idx, task: t });
      });
      const activeCfg = matches.length ? matches[0].task.config || {} : getTaskPreset(item.type);
      const desc = matches.length
        ? matches[0].task.summary || item.format(activeCfg)
        : item.format(activeCfg);

      const tile = buildTaskTile({
        iconHtml: ICONS[item.type] || ICONS.exploration,
        title: item.label,
        desc,
        selectedCount: matches.length,
        onToggle: async () => {
          if (isRunning) {
            showToast("运行中暂不支持修改队列");
            return;
          }
          if (matches.length === 0) {
            const preset = getTaskPreset(item.type);
            if (item.type === "equip_souls" && !preset.team_name) {
              openTaskConfigModal(item.type, null, preset);
              return;
            }
            await addTaskToQueue(item.type, preset);
          } else if (matches.length === 1) {
            await deleteTask(matches[0].idx, true);
          } else {
            switchOverviewTab("selected");
            showToast(`队列中有 ${matches.length} 项「${item.label}」，已切到已选列表`);
          }
        },
        onConfigure: () => {
          if (matches.length === 1) {
            openTaskConfigModal(item.type, matches[0].idx, matches[0].task.config || {});
          } else {
            openTaskConfigModal(item.type, null, getTaskPreset(item.type));
          }
        },
        contextItems: [
          {
            label: "配置",
            onSelect: () => {
              if (matches.length === 1) {
                openTaskConfigModal(item.type, matches[0].idx, matches[0].task.config || {});
              } else {
                openTaskConfigModal(item.type, null, getTaskPreset(item.type));
              }
            },
          },
          { separator: true },
          matches.length === 0
            ? {
                label: "加入队列",
                disabled: isRunning,
                onSelect: async () => {
                  const preset = getTaskPreset(item.type);
                  if (item.type === "equip_souls" && !preset.team_name) {
                    openTaskConfigModal(item.type, null, preset);
                    return;
                  }
                  await addTaskToQueue(item.type, preset);
                },
              }
            : matches.length === 1
              ? {
                  label: "移出队列",
                  danger: true,
                  disabled: isRunning,
                  onSelect: () => deleteTask(matches[0].idx, true),
                }
              : {
                  label: `查看已选 (${matches.length})`,
                  onSelect: () => switchOverviewTab("selected"),
                },
        ],
      });

      (item.group === "daily" ? dailyGrid : otherGrid).append(tile);
    });

    if (!state.scripts.length) {
      const empty = document.createElement("div");
      empty.className = "queue-empty";
      empty.style.gridColumn = "1 / -1";
      empty.style.padding = "22px 16px";
      empty.textContent = "暂无自定义 .oas 脚本，点右上角「+ 新建脚本」前往脚本工坊编写";
      scriptGrid.append(empty);
      return;
    }

    state.scripts.forEach((script) => {
      const matches = [];
      queuedTasks.forEach((t, idx) => {
        if (t.task_type === "custom_script" && t.config?.name === script.name) {
          matches.push({ idx, task: t });
        }
      });
      const firstLine =
        (script.code || "")
          .split("\n")
          .map((l) => l.trim())
          .find((l) => l && !l.startsWith("#")) || ".oas 自定义脚本";

      const tile = buildTaskTile({
        iconHtml: ICONS.custom_script,
        title: script.name,
        desc: firstLine,
        selectedCount: matches.length,
        onToggle: async () => {
          if (isRunning) {
            showToast("运行中暂不支持修改队列");
            return;
          }
          if (matches.length === 0) {
            await addTaskToQueue("custom_script", { name: script.name });
          } else if (matches.length === 1) {
            await deleteTask(matches[0].idx, true);
          } else {
            switchOverviewTab("selected");
          }
        },
        onConfigure: () => {
          switchView("scripts");
          selectScript(script.name);
        },
        contextItems: [
          {
            label: "编辑",
            onSelect: () => {
              switchView("scripts");
              selectScript(script.name);
            },
          },
          { separator: true },
          matches.length === 0
            ? {
                label: "加入队列",
                disabled: isRunning,
                onSelect: () => addTaskToQueue("custom_script", { name: script.name }),
              }
            : matches.length === 1
              ? {
                  label: "移出队列",
                  danger: true,
                  disabled: isRunning,
                  onSelect: () => deleteTask(matches[0].idx, true),
                }
              : {
                  label: `查看已选 (${matches.length})`,
                  onSelect: () => switchOverviewTab("selected"),
                },
        ],
      });
      scriptGrid.append(tile);
    });
  }

  // ------------------------------------------------------------------
  // 已选执行顺序列表
  // ------------------------------------------------------------------
  const STATUS_TEXT = {
    pending: "待执行",
    running: "运行中",
    paused: "已暂停",
    completed: "已完成",
    failed: "失败",
    stopped: "已停止",
  };

  function buildQueueRenderKey(tasks, isRunning) {
    return JSON.stringify({
      isRunning: Boolean(isRunning),
      tasks: tasks.map((t, idx) => [
        t.id ?? idx,
        t.task_type,
        t.label,
        t.status,
        t.summary,
        t.result_summary || "",
      ]),
    });
  }

  function updateQueueRowInPlace(row, task, idx, totalCount, isRunning) {
    row.className = `queue-item status-${task.status}`;
    const indexEl = row.querySelector(".queue-index");
    if (indexEl) indexEl.textContent = String(idx + 1).padStart(2, "0");
    const titleText = row.querySelector(".queue-title-text");
    if (titleText) titleText.textContent = task.label;
    const badge = row.querySelector(".badge");
    if (badge) {
      badge.className = `badge ${task.status}`;
      badge.textContent = STATUS_TEXT[task.status] || task.status;
    }
    const summary = row.querySelector(".queue-summary");
    if (summary) {
      summary.textContent = task.result_summary
        ? `${task.summary} · ${task.result_summary}`
        : task.summary;
    }
    const buttons = row.querySelectorAll(".queue-actions button");
    if (buttons.length >= 5) {
      buttons[0].disabled = isRunning;
      buttons[1].disabled = isRunning;
      buttons[2].disabled = isRunning || idx === 0;
      buttons[3].disabled = isRunning || idx === totalCount - 1;
      buttons[4].disabled = isRunning;
    }
  }

  function renderQueue(tasks, isRunning) {
    const container = $("#queue-list");
    if (!container) return;

    const renderKey = buildQueueRenderKey(tasks, isRunning);
    if (renderKey === state.lastQueueRenderKey) return;
    state.lastQueueRenderKey = renderKey;

    if (!tasks.length) {
      container.innerHTML =
        '<div class="queue-empty">暂无已选任务，切回「全部」点击任意玻璃卡片即可加入执行顺序</div>';
      return;
    }

    const existingRows = Array.from(container.children);
    const canPatchInPlace =
      existingRows.length === tasks.length &&
      existingRows.every(
        (el, idx) =>
          el.classList.contains("queue-item") &&
          el.dataset.taskId === String(tasks[idx].id ?? idx) &&
          el.dataset.taskType === String(tasks[idx].task_type || "")
      );

    if (canPatchInPlace) {
      tasks.forEach((task, idx) => {
        updateQueueRowInPlace(existingRows[idx], task, idx, tasks.length, isRunning);
      });
      return;
    }

    container.innerHTML = "";
    tasks.forEach((task, idx) => {
      const row = document.createElement("div");
      row.className = `queue-item status-${task.status}`;
      row.dataset.taskId = String(task.id ?? idx);
      row.dataset.taskType = String(task.task_type || "");

      const left = document.createElement("div");
      left.className = "queue-item-left";

      const indexEl = document.createElement("span");
      indexEl.className = "queue-index mono";
      indexEl.textContent = String(idx + 1).padStart(2, "0");

      const info = document.createElement("div");
      info.className = "queue-info";

      const title = document.createElement("div");
      title.className = "queue-title";
      const titleText = document.createElement("span");
      titleText.className = "queue-title-text";
      titleText.textContent = task.label;
      const badge = document.createElement("span");
      badge.className = `badge ${task.status}`;
      badge.textContent = STATUS_TEXT[task.status] || task.status;
      title.append(titleText, badge);

      const summary = document.createElement("div");
      summary.className = "queue-summary";
      summary.textContent = task.result_summary
        ? `${task.summary} · ${task.result_summary}`
        : task.summary;

      info.append(title, summary);
      left.append(indexEl, info);

      const actions = document.createElement("div");
      actions.className = "queue-actions";

      const openRowConfig = () => {
        const curTask = (state.snapshot?.tasks || [])[idx] || task;
        if (curTask.task_type === "custom_script") {
          switchView("scripts");
          selectScript(curTask.config?.name || "");
        } else {
          openTaskConfigModal(curTask.task_type, idx, curTask.config || {});
        }
      };

      row.addEventListener("contextmenu", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        const curTask = (state.snapshot?.tasks || [])[idx] || task;
        const runningNow = Boolean(state.snapshot?.is_running);
        openContextMenu(
          ev.clientX,
          ev.clientY,
          [
            {
              label: curTask.task_type === "custom_script" ? "编辑" : "配置",
              onSelect: openRowConfig,
            },
            {
              label: "复制",
              disabled: runningNow,
              onSelect: () => addTaskToQueue(curTask.task_type, curTask.config || {}),
            },
            {
              label: "上移",
              disabled: runningNow || idx === 0,
              onSelect: () => moveTask(idx, -1),
            },
            {
              label: "下移",
              disabled: runningNow || idx === tasks.length - 1,
              onSelect: () => moveTask(idx, 1),
            },
            { separator: true },
            {
              label: "移除",
              danger: true,
              disabled: runningNow,
              onSelect: () => deleteTask(idx, false),
            },
          ],
          row
        );
      });

      const editBtn = document.createElement("button");
      editBtn.className = "icon-pill";
      editBtn.title = "配置";
      editBtn.textContent = "✎";
      editBtn.disabled = isRunning;
      editBtn.addEventListener("click", openRowConfig);

      const dupBtn = document.createElement("button");
      dupBtn.className = "icon-pill";
      dupBtn.title = "复制";
      dupBtn.textContent = "+";
      dupBtn.disabled = isRunning;
      dupBtn.addEventListener("click", () => {
        const curTask = (state.snapshot?.tasks || [])[idx] || task;
        addTaskToQueue(curTask.task_type, curTask.config || {});
      });

      const upBtn = document.createElement("button");
      upBtn.className = "icon-pill";
      upBtn.title = "上移";
      upBtn.textContent = "↑";
      upBtn.disabled = isRunning || idx === 0;
      upBtn.addEventListener("click", () => moveTask(idx, -1));

      const downBtn = document.createElement("button");
      downBtn.className = "icon-pill";
      downBtn.title = "下移";
      downBtn.textContent = "↓";
      downBtn.disabled = isRunning || idx === tasks.length - 1;
      downBtn.addEventListener("click", () => moveTask(idx, 1));

      const delBtn = document.createElement("button");
      delBtn.className = "icon-pill danger";
      delBtn.title = "移除";
      delBtn.textContent = "×";
      delBtn.disabled = isRunning;
      delBtn.addEventListener("click", () => deleteTask(idx, false));

      actions.append(editBtn, dupBtn, upBtn, downBtn, delBtn);
      row.append(left, actions);
      container.append(row);
    });
  }

  async function addTaskToQueue(taskType, config) {
    try {
      const snap = await apiFetch("/api/queue/tasks", {
        method: "POST",
        body: JSON.stringify({ task_type: taskType, config }),
      });
      renderState(snap);
    } catch (err) {
      showToast(err.message);
    }
  }

  async function moveTask(index, delta) {
    try {
      const snap = await apiFetch("/api/queue/move", {
        method: "POST",
        body: JSON.stringify({ index, delta }),
      });
      renderState(snap);
    } catch (err) {
      showToast(err.message);
    }
  }

  async function deleteTask(index, silent = false) {
    try {
      const snap = await apiFetch(`/api/queue/tasks/${index}`, { method: "DELETE" });
      renderState(snap);
      if (!silent) showToast("已移除任务");
    } catch (err) {
      showToast(err.message);
    }
  }

  // ------------------------------------------------------------------
  // 任务参数配置弹层（由 task_config.js 提供）
  // ------------------------------------------------------------------
  const { collectTaskConfig, openTaskConfigModal } = window.ShiranuiTaskConfig.create({
    $,
    DEFAULT_AWAKENING_STAGES,
    DEFAULT_SOUL_DUNGEONS,
    ICONS,
    TASK_BY_TYPE,
    escapeHtml,
    openModal,
    state,
  });

  // ------------------------------------------------------------------
  // .oas 实时语法高亮引擎（由 dsl_highlight.js 提供）
  // ------------------------------------------------------------------
  const {
    DSL_TASK_NAMES,
    DSL_STATE_NAMES,
    DSL_ACTION_NAMES,
    DSL_MODIFIERS,
    COND_KW,
    REPEAT_KW,
    WORD_OPS,
    DSL_KW,
    getStringContext,
    highlightFString,
    highlightOasCode,
  } = window.ShiranuiHighlight;

  function applyEditorTypography() {
    const card = $(".scripts-editor-card");
    if (!card) return;
    const fontKey = localStorage.getItem(EDITOR_FONT_KEY) || "jetbrains";
    const fontStack = EDITOR_FONTS[fontKey] || EDITOR_FONTS.jetbrains;
    const size = Math.min(22, Math.max(11, Number(localStorage.getItem(EDITOR_SIZE_KEY)) || 13));
    card.style.setProperty("--editor-font", fontStack);
    card.style.setProperty("--editor-font-size", `${size}px`);
    const sel = $("#editor-font-select");
    if (sel && EDITOR_FONTS[fontKey]) sel.value = fontKey;
    const lbl = $("#editor-size-label");
    if (lbl) lbl.textContent = `${size}px`;
  }

  function ensureCursorVisible(ta) {
    if (!ta || !ta.clientHeight || !ta.clientWidth) return;
    const { row, col } = getCursorRowCol(ta);
    const style = getComputedStyle(ta);
    const padTop = parseFloat(style.paddingTop) || 2;
    const padBottom = parseFloat(style.paddingBottom) || 12;
    const padLeft = parseFloat(style.paddingLeft) || 6;
    const padRight = parseFloat(style.paddingRight) || 10;
    const fontSize = parseFloat(style.fontSize) || 13;
    const computedLh = parseFloat(style.lineHeight);
    const lineHeight = Number.isFinite(computedLh) ? computedLh : fontSize * 1.42;
    const font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;

    // 纵向跟随光标
    const caretTop = padTop + row * lineHeight;
    const caretBottom = caretTop + lineHeight;
    const marginY = Math.min(lineHeight, Math.floor(ta.clientHeight / 4));
    if (caretTop < ta.scrollTop + marginY) {
      ta.scrollTop = Math.max(0, caretTop - marginY);
    } else if (caretBottom > ta.scrollTop + ta.clientHeight - marginY) {
      ta.scrollTop = Math.max(0, caretBottom - ta.clientHeight + marginY + padBottom * 0.25);
    }

    // 横向跟随光标（兼容中英文混排宽度）
    const lines = ta.value.split("\n");
    const line = lines[row] || "";
    const prefix = line.slice(0, col).replace(/\t/g, "    ");
    const curCh = (line[col] || " ") === "\t" ? "    " : (line[col] || " ");
    const caretLeft = padLeft + measureTextWidth(prefix, font);
    const caretRight = caretLeft + Math.max(8, measureTextWidth(curCh, font));
    const marginX = Math.min(48, Math.floor(ta.clientWidth / 6));
    if (col === 0 || caretLeft <= padLeft + marginX) {
      ta.scrollLeft = 0;
    } else if (caretLeft < ta.scrollLeft + marginX) {
      ta.scrollLeft = Math.max(0, caretLeft - marginX);
    } else if (caretRight > ta.scrollLeft + ta.clientWidth - marginX) {
      ta.scrollLeft = Math.max(0, caretRight - ta.clientWidth + marginX + padRight);
    }
  }

  function syncCodeEditorVisuals({ scrollIntoView = false } = {}) {
    const ta = $("#script-code-input");
    const pre = $("#code-highlight");
    const gutter = $("#code-gutter");
    const val = ta.value;
    const { row, col } = getCursorRowCol(ta);
    const showBlockCaret = Boolean(
      state.vim &&
        state.vim.enabled &&
        state.vim.mode === "NORMAL" &&
        (val.length > 0 || document.activeElement === ta)
    );
    const ph = ta.getAttribute("placeholder") || "";
    if (val.length === 0 && showBlockCaret && ph) {
      const chars = Array.from(ph);
      const first = escapeHtml(chars[0] || " ");
      const rest = escapeHtml(chars.slice(1).join(""));
      pre.innerHTML =
        `<span class="code-placeholder-line"><span class="vim-block-caret">${first}</span>${rest}</span>\n`;
    } else {
      pre.innerHTML =
        highlightOasCode(
          val,
          showBlockCaret ? row : -1,
          showBlockCaret ? col : -1,
          state.diagnostics,
          state.search.matches,
          state.search.activeIndex
        ) + "\n";
    }

    const severityByLine = new Map();
    for (const d of state.diagnostics) {
      const ln = Number(d.line) || 1;
      const cur = severityByLine.get(ln);
      if (d.severity === "error" || !cur) severityByLine.set(ln, d.severity);
    }

    const lineCount = Math.max(1, val.split("\n").length);
    const gutterHtml = [];
    for (let i = 1; i <= lineCount; i++) {
      const sev = severityByLine.get(i);
      const isActive = i === row + 1 ? " active" : "";
      const cls = (sev === "error" ? " has-err" : sev === "warning" ? " has-warn" : "") + isActive;
      const dot =
        sev === "error"
          ? '<span class="gutter-dot err"></span>'
          : sev === "warning"
          ? '<span class="gutter-dot warn"></span>'
          : "";
      gutterHtml.push(`<div class="gutter-line${cls}">${dot}<span>${i}</span></div>`);
    }
    gutter.innerHTML = gutterHtml.join("");

    const posEl = $("#editor-cursor-pos");
    if (posEl) posEl.textContent = `Ln ${row + 1}, Col ${col + 1}`;
    if (scrollIntoView) ensureCursorVisible(ta);
    syncCodeScroll();
  }

  function syncCursorLine() {
    const cl = $("#code-cursorline");
    const ta = $("#script-code-input");
    if (!cl || !ta) return;
    const { row } = getCursorRowCol(ta);
    const style = getComputedStyle(ta);
    const padTop = parseFloat(style.paddingTop) || 2;
    const fontSize = parseFloat(style.fontSize) || 13;
    const computedLh = parseFloat(style.lineHeight);
    const lineHeight = Number.isFinite(computedLh) ? computedLh : fontSize * 1.42;
    cl.style.top = `${padTop + row * lineHeight - ta.scrollTop}px`;
    cl.style.height = `${lineHeight}px`;
  }

  function syncCodeScroll() {
    const ta = $("#script-code-input");
    const pre = $("#code-highlight");
    const gutter = $("#code-gutter");
    pre.scrollTop = ta.scrollTop;
    pre.scrollLeft = ta.scrollLeft;
    gutter.scrollTop = ta.scrollTop;
    syncCursorLine();
  }

  function getCursorRowCol(ta) {
    const pos = ta.selectionStart || 0;
    const before = ta.value.slice(0, pos);
    const lines = before.split("\n");
    return { row: lines.length - 1, col: lines[lines.length - 1].length, pos };
  }

  // ------------------------------------------------------------------
  // Mini-LSP 悬浮提示、补全与实时校验（由 editor_lsp.js 提供）
  // ------------------------------------------------------------------
  const {
    measureTextWidth, getRowColFromPointer, lookupHoverAt, hideHoverCard, makeHoverKey, showHoverCard, showHoverAtCursor, jumpToFirstDiagnostic, hideCompletions, renderCompletionPopup, acceptCompletion, requestCompletions, setHint, scheduleLiveValidate,
  } = window.ShiranuiEditorLSP.create({
    $,
    apiFetch,
    ensureCursorVisible,
    escapeHtml,
    getCursorRowCol,
    state,
    syncCodeEditorVisuals,
    syncCodeScroll,
  });
  // ------------------------------------------------------------------
  // 脚本库与帮助文档
  // ------------------------------------------------------------------
  async function loadScripts() {
    try {
      const data = await apiFetch("/api/scripts");
      state.scripts = data.scripts || [];
      state.defaultTemplate = data.default_template || "";
      renderScriptsList();
      if (state.snapshot) {
        renderTaskGrids(state.snapshot.tasks || [], Boolean(state.snapshot.is_running));
      }
      if (!state.selectedScript && state.scripts.length && !state.isNewScript) {
        selectScript(state.scripts[0].name);
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  let contextMenuAnchor = null;

  function hideContextMenu() {
    const menu = $("#context-menu");
    if (menu) {
      menu.classList.add("hidden");
      menu.innerHTML = "";
    }
    if (contextMenuAnchor) {
      contextMenuAnchor.classList.remove("context-open");
      contextMenuAnchor = null;
    }
  }

  function openContextMenu(x, y, items, anchorEl = null) {
    hideContextMenu();
    const menu = $("#context-menu");
    if (!menu || !items.length) return;
    items.forEach((item) => {
      if (item.separator) {
        const sep = document.createElement("div");
        sep.className = "context-menu-sep";
        sep.setAttribute("role", "separator");
        menu.append(sep);
        return;
      }
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `context-menu-item${item.danger ? " danger" : ""}`;
      btn.setAttribute("role", "menuitem");
      btn.disabled = Boolean(item.disabled);
      const labelEl = document.createElement("span");
      labelEl.textContent = item.label;
      btn.append(labelEl);
      if (item.hint) {
        const hintEl = document.createElement("span");
        hintEl.className = "context-menu-hint";
        hintEl.textContent = item.hint;
        btn.append(hintEl);
      }
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (btn.disabled) return;
        hideContextMenu();
        item.onSelect?.();
      });
      menu.append(btn);
    });
    if (anchorEl) {
      anchorEl.classList.add("context-open");
      contextMenuAnchor = anchorEl;
    }
    menu.style.left = "0px";
    menu.style.top = "0px";
    menu.classList.remove("hidden");
    const rect = menu.getBoundingClientRect();
    const left = Math.max(8, Math.min(x, window.innerWidth - rect.width - 8));
    const top = Math.max(8, Math.min(y, window.innerHeight - rect.height - 8));
    menu.style.left = `${left}px`;
    menu.style.top = `${top}px`;
  }

  function findScriptRow(name) {
    return Array.from($$("#scripts-list .script-row")).find(
      (el) => el.dataset.scriptName === name
    ) || null;
  }

  async function renameScriptByName(oldName, newName) {
    const trimmed = String(newName || "").trim();
    if (!trimmed) {
      showToast("脚本名称不能为空");
      return false;
    }
    if (trimmed === oldName) return true;
    try {
      const res = await apiFetch(`/api/scripts/${encodeURIComponent(oldName)}/rename`, {
        method: "POST",
        body: JSON.stringify({ new_name: trimmed }),
      });
      if (state.selectedScript === oldName && !state.isNewScript) {
        state.selectedScript = res.name;
        $("#script-name-input").value = res.name;
      }
      await loadScripts();
      showToast(`已重命名为「${res.name}」`);
      return true;
    } catch (err) {
      showToast(err.message);
      return false;
    }
  }

  async function duplicateScriptByName(sourceName) {
    const found = state.scripts.find((s) => s.name === sourceName);
    if (!found) return;
    const existing = new Set(state.scripts.map((s) => s.name));
    let candidate = `${sourceName}_copy`;
    let n = 2;
    while (existing.has(candidate)) {
      candidate = `${sourceName}_copy${n}`;
      n += 1;
    }
    try {
      await apiFetch("/api/scripts", {
        method: "POST",
        body: JSON.stringify({ name: candidate, code: found.code || "" }),
      });
      await loadScripts();
      selectScript(candidate);
      showToast(`已创建副本「${candidate}」`);
    } catch (err) {
      showToast(err.message);
    }
  }

  async function deleteScriptByName(name) {
    if (!name) return;
    try {
      await apiFetch(`/api/scripts/${encodeURIComponent(name)}`, { method: "DELETE" });
      if (state.selectedScript === name) {
        state.selectedScript = null;
      }
      await loadScripts();
      if (!state.scripts.length && !state.isNewScript) {
        $("#script-name-input").value = "";
        $("#script-code-input").value = "";
        $("#btn-delete-script").disabled = true;
        syncCodeEditorVisuals();
      }
      showToast(`已删除脚本「${name}」`);
    } catch (err) {
      showToast(err.message);
    }
  }

  function startInlineRenameScript(rowEl, oldName) {
    hideContextMenu();
    if (!rowEl || rowEl.classList.contains("renaming")) return;
    rowEl.classList.add("renaming");
    rowEl.innerHTML = "";

    const input = document.createElement("input");
    input.type = "text";
    input.className = "script-row-rename-input";
    input.value = oldName;
    input.setAttribute("aria-label", "重命名脚本");
    rowEl.append(input);
    input.focus();
    input.select();

    let finished = false;
    const finish = async (commit) => {
      if (finished) return;
      finished = true;
      if (!commit) {
        renderScriptsList();
        return;
      }
      const next = input.value.trim();
      if (!next) {
        showToast("脚本名称不能为空");
        renderScriptsList();
        return;
      }
      if (next === oldName) {
        renderScriptsList();
        return;
      }
      input.disabled = true;
      const ok = await renameScriptByName(oldName, next);
      if (!ok) renderScriptsList();
    };

    input.addEventListener("keydown", (ev) => {
      ev.stopPropagation();
      if (ev.key === "Enter") {
        ev.preventDefault();
        finish(true);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        finish(false);
      }
    });
    input.addEventListener("click", (ev) => ev.stopPropagation());
    input.addEventListener("dblclick", (ev) => ev.stopPropagation());
    input.addEventListener("contextmenu", (ev) => ev.stopPropagation());
    input.addEventListener("blur", () => finish(true));
  }

  function renderScriptsList() {
    hideContextMenu();
    const list = $("#scripts-list");
    list.innerHTML = "";
    if (!state.scripts.length) {
      list.innerHTML = '<div class="queue-empty" style="padding:20px 12px">暂无脚本</div>';
      return;
    }
    state.scripts.forEach((item) => {
      const row = document.createElement("div");
      row.className = `script-row${state.selectedScript === item.name && !state.isNewScript ? " active" : ""}`;
      row.setAttribute("role", "button");
      row.tabIndex = 0;
      row.dataset.scriptName = item.name;
      row.title = "双击重命名 · 右键更多操作";

      const label = document.createElement("span");
      label.className = "script-row-label";
      label.textContent = item.name;
      row.append(label);

      row.addEventListener("click", () => {
        if (row.classList.contains("renaming")) return;
        selectScript(item.name);
      });
      row.addEventListener("dblclick", (ev) => {
        ev.preventDefault();
        ev.stopPropagation();
        if (row.classList.contains("renaming")) return;
        if (state.selectedScript !== item.name || state.isNewScript) {
          selectScript(item.name);
        }
        startInlineRenameScript(findScriptRow(item.name), item.name);
      });
      row.addEventListener("keydown", (ev) => {
        if (row.classList.contains("renaming")) return;
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          selectScript(item.name);
        }
      });
      row.addEventListener("contextmenu", (ev) => {
        if (row.classList.contains("renaming")) return;
        ev.preventDefault();
        ev.stopPropagation();
        openContextMenu(
          ev.clientX,
          ev.clientY,
          [
            {
              label: "重命名",
              hint: "双击",
              onSelect: () => {
                if (state.selectedScript !== item.name || state.isNewScript) {
                  selectScript(item.name);
                }
                startInlineRenameScript(findScriptRow(item.name), item.name);
              },
            },
            {
              label: "复制",
              onSelect: () => duplicateScriptByName(item.name),
            },
            {
              label: "加入队列",
              disabled: Boolean(state.snapshot?.is_running),
              onSelect: () => addTaskToQueue("custom_script", { name: item.name }),
            },
            { separator: true },
            {
              label: "删除",
              danger: true,
              onSelect: () => deleteScriptByName(item.name),
            },
          ],
          row
        );
      });
      list.append(row);
    });
  }

  function selectScript(name) {
    const found = state.scripts.find((s) => s.name === name);
    if (!found) return;
    state.selectedScript = found.name;
    state.isNewScript = false;
    state.diagnostics = [];
    $("#script-name-input").value = found.name;
    $("#script-code-input").value = found.code || "";
    $("#btn-delete-script").disabled = false;
    hideCompletions();
    hideHoverCard();
    state.vim?.resetBuffer();
    syncCodeEditorVisuals();
    renderScriptsList();
    scheduleLiveValidate(true);
  }

  function startNewScript() {
    state.isNewScript = true;
    state.selectedScript = null;
    state.diagnostics = [];
    $("#script-name-input").value = "";
    const firstTime = state.scripts.length === 0 && !localStorage.getItem(SEEN_TEMPLATE_KEY);
    if (firstTime && state.defaultTemplate) {
      $("#script-code-input").value = state.defaultTemplate;
      localStorage.setItem(SEEN_TEMPLATE_KEY, "1");
    } else {
      $("#script-code-input").value = "";
    }
    $("#btn-delete-script").disabled = true;
    hideCompletions();
    hideHoverCard();
    state.vim?.resetBuffer();
    syncCodeEditorVisuals();
    renderScriptsList();
    scheduleLiveValidate(true);
    $("#script-name-input").focus();
  }

  function insertDefaultTemplate() {
    const tpl = state.defaultTemplate || "";
    if (!tpl) {
      showToast("暂无可用示例模板");
      return;
    }
    const ta = $("#script-code-input");
    if (!ta) return;
    if (!ta.value.trim()) {
      ta.value = tpl;
      ta.setSelectionRange(0, 0);
    } else {
      const pos = ta.selectionStart ?? ta.value.length;
      const prefix = pos > 0 && ta.value[pos - 1] !== "\n" ? "\n\n" : "";
      const suffix = pos < ta.value.length && ta.value[pos] !== "\n" ? "\n" : "";
      ta.value = ta.value.slice(0, pos) + prefix + tpl + suffix + ta.value.slice(pos);
      const nextPos = pos + prefix.length + tpl.length;
      ta.setSelectionRange(nextPos, nextPos);
    }
    localStorage.setItem(SEEN_TEMPLATE_KEY, "1");
    hideHoverCard();
    syncCodeEditorVisuals();
    scheduleLiveValidate(true);
    ta.focus();
    showToast("已插入默认 .oas 模板");
  }

  async function saveCurrentScript() {
    const name = $("#script-name-input").value.trim();
    if (!name) {
      showToast("请先输入脚本名称");
      $("#script-name-input").focus();
      return;
    }
    try {
      await apiFetch(`/api/scripts/${encodeURIComponent(name)}`, {
        method: "PUT",
        body: JSON.stringify({ code: $("#script-code-input").value }),
      });
      state.selectedScript = name;
      state.isNewScript = false;
      await loadScripts();
      selectScript(name);
      setHint("已保存", "ok");
      showToast(`已保存脚本「${name}」`);
    } catch (err) {
      setHint(`保存失败：${err.message}`, "err");
      showToast(err.message);
    }
  }

  function formatDocInline(text) {
    const parts = String(text || "").split(/(`[^`]+`)/g);
    return parts
      .map((part, idx) => {
        if (idx % 2 === 1) {
          return `<code>${escapeHtml(part.slice(1, -1))}</code>`;
        }
        return escapeHtml(part).replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
      })
      .join("");
  }

  function renderDocSectionBody(lines) {
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) {
        i += 1;
        continue;
      }
      if (line.trim().startsWith("```")) {
        const codeLines = [];
        i += 1;
        while (i < lines.length && !lines[i].trim().startsWith("```")) {
          codeLines.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1;
        const rawCode = codeLines.join("\n").replace(/\n+$/, "");
        const encoded = encodeURIComponent(rawCode);
        out.push(`
          <div class="doc-code-card">
            <div class="doc-code-head">
              <span class="mono">.oas</span>
              <div class="doc-code-actions">
                <button type="button" class="doc-code-btn" data-doc-copy="${encoded}">复制</button>
                <button type="button" class="doc-code-btn" data-doc-insert="${encoded}">插入编辑器</button>
              </div>
            </div>
            <pre class="doc-code-pre"><code>${highlightOasCode(rawCode)}</code></pre>
          </div>
        `);
        continue;
      }
      if (/^\s*-\s+/.test(line)) {
        const items = [];
        while (i < lines.length && /^\s*-\s+/.test(lines[i])) {
          const m = lines[i].match(/^(\s*)-\s+(.*)$/);
          const indent = m[1].length;
          const text = m[2];
          if (indent >= 2 && items.length) {
            items[items.length - 1].sub.push(text);
          } else {
            items.push({ text, sub: [] });
          }
          i += 1;
        }
        const listHtml = items
          .map((it) => {
            const subHtml = it.sub.length
              ? `<ul class="doc-sublist">${it.sub.map((s) => `<li>${formatDocInline(s)}</li>`).join("")}</ul>`
              : "";
            return `<li>${formatDocInline(it.text)}${subHtml}</li>`;
          })
          .join("");
        out.push(`<ul class="doc-list">${listHtml}</ul>`);
        continue;
      }
      const paraLines = [];
      while (i < lines.length && lines[i].trim() && !lines[i].trim().startsWith("```") && !/^\s*-\s+/.test(lines[i])) {
        paraLines.push(lines[i].trim());
        i += 1;
      }
      out.push(`<p class="doc-p">${formatDocInline(paraLines.join(" "))}</p>`);
    }
    return out.join("");
  }

  function renderDocsDrawer(query = "") {
    const md = state.meta.script_api_docs || "";
    const container = $("#docs-content");
    const toc = $("#docs-toc");
    if (!container || !toc) return;

    const lines = md.replace(/\r\n/g, "\n").split("\n");
    const sections = [];
    let current = null;
    for (const line of lines) {
      if (!current && (line.startsWith("# ") || !line.trim())) continue;
      if (line.startsWith("## ")) {
        current = { title: line.slice(3).trim(), lines: [] };
        sections.push(current);
      } else {
        if (!current) {
          current = { title: "概览", lines: [] };
          sections.push(current);
        }
        current.lines.push(line);
      }
    }

    const q = query.trim().toLowerCase();
    const filtered = q
      ? sections.filter(
          (sec) =>
            sec.title.toLowerCase().includes(q) ||
            sec.lines.join("\n").toLowerCase().includes(q)
        )
      : sections;

    const setActiveToc = (activeIdx) => {
      toc.querySelectorAll(".docs-toc-btn").forEach((b, i) => {
        b.classList.toggle("active", i === activeIdx);
      });
    };

    toc.innerHTML = "";
    sections.forEach((sec, idx) => {
      const shortTitle = sec.title
        .replace(/^\d+\.\s*/, "")
        .replace(/（[^）]*）/g, "");
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `docs-toc-btn${idx === 0 ? " active" : ""}`;
      btn.textContent = `${idx + 1}. ${shortTitle}`;
      btn.addEventListener("click", () => {
        const search = $("#docs-search-input");
        if (search && search.value) {
          search.value = "";
          renderDocsDrawer("");
        }
        setActiveToc(idx);
        const target = document.getElementById(`doc-sec-${idx}`);
        target?.scrollIntoView({ behavior: "smooth", block: "start" });
      });
      toc.append(btn);
    });

    if (!filtered.length) {
      container.innerHTML = '<div class="docs-empty">未找到匹配的语法或关键词</div>';
      return;
    }

    container.innerHTML = filtered
      .map((sec) => {
        const origIdx = sections.indexOf(sec);
        const numMatch = sec.title.match(/^(\d+)\.\s*(.*)$/);
        const num = numMatch ? numMatch[1] : String(origIdx + 1);
        const heading = numMatch ? numMatch[2] : sec.title;
        return `
          <section id="doc-sec-${origIdx}" class="doc-section">
            <h4 class="doc-section-title">
              <span class="doc-section-num">${escapeHtml(num)}</span>
              <span>${formatDocInline(heading)}</span>
            </h4>
            ${renderDocSectionBody(sec.lines)}
          </section>
        `;
      })
      .join("");

    container.onscroll = () => {
      if ($("#docs-search-input")?.value) return;
      const topOffset = container.scrollTop + 28;
      let activeIdx = 0;
      sections.forEach((_, idx) => {
        const el = document.getElementById(`doc-sec-${idx}`);
        if (el && el.offsetTop - container.offsetTop <= topOffset) {
          activeIdx = idx;
        }
      });
      setActiveToc(activeIdx);
    };

    container.querySelectorAll("[data-doc-copy]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const code = decodeURIComponent(btn.getAttribute("data-doc-copy") || "");
        try {
          await navigator.clipboard.writeText(code);
          showToast("示例代码已复制");
        } catch {
          showToast("复制失败");
        }
      });
    });

    container.querySelectorAll("[data-doc-insert]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const snippet = decodeURIComponent(btn.getAttribute("data-doc-insert") || "");
        const ta = $("#script-code-input");
        if (!ta) return;
        const pos = ta.selectionStart ?? ta.value.length;
        const prefix = pos > 0 && ta.value[pos - 1] !== "\n" ? "\n" : "";
        const suffix = pos < ta.value.length && ta.value[pos] !== "\n" ? "\n" : "";
        ta.value = ta.value.slice(0, pos) + prefix + snippet + suffix + ta.value.slice(pos);
        const nextPos = pos + prefix.length + snippet.length;
        ta.setSelectionRange(nextPos, nextPos);
        syncCodeEditorVisuals();
        scheduleLiveValidate(true);
        closeDocsDrawer();
        ta.focus();
        showToast("已插入示例代码");
      });
    });
  }

  function openDocsDrawer() {
    const search = $("#docs-search-input");
    if (search) search.value = "";
    renderDocsDrawer("");
    $("#drawer-docs").classList.remove("hidden");
  }

  function closeDocsDrawer() {
    $("#drawer-docs").classList.add("hidden");
  }

  // ------------------------------------------------------------------
  // 日志流
  // ------------------------------------------------------------------
  async function loadLogs() {
    const minLevel = Number($("#log-level-select").value || 20);
    try {
      const data = await apiFetch(`/api/logs?min_level=${minLevel}&limit=300`);
      state.logs = data.logs || [];
      renderFilteredLogs();
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderFilteredLogs() {
    const minLevel = Number($("#log-level-select").value || 20);
    const q = ($("#log-search-input").value || "").trim().toLowerCase();
    const box = $("#logs-container");
    box.innerHTML = "";
    state.logs.forEach((entry) => {
      if ((entry.level_no || 20) < minLevel) return;
      const text = entry.formatted || entry.message || "";
      if (q && !text.toLowerCase().includes(q)) return;
      const div = document.createElement("div");
      div.className = `log-line ${entry.level || "INFO"}`;
      div.textContent = text;
      box.append(div);
    });
    if ($("#chk-log-autoscroll").checked) box.scrollTop = box.scrollHeight;
  }

  function appendLogLine(entry) {
    state.logs.push(entry);
    if (state.logs.length > 500) state.logs.shift();
    const minLevel = Number($("#log-level-select").value || 20);
    if ((entry.level_no || 20) < minLevel) return;
    const text = entry.formatted || entry.message || "";
    const q = ($("#log-search-input").value || "").trim().toLowerCase();
    if (q && !text.toLowerCase().includes(q)) return;
    const box = $("#logs-container");
    const div = document.createElement("div");
    div.className = `log-line ${entry.level || "INFO"}`;
    div.textContent = text;
    box.append(div);
    while (box.children.length > 400) box.removeChild(box.firstChild);
    if ($("#chk-log-autoscroll").checked) box.scrollTop = box.scrollHeight;
  }

  // ------------------------------------------------------------------
  // 手机远程遥控配对弹窗（由 remote_modal.js 提供）
  // ------------------------------------------------------------------
  const { openRemoteModal } = window.ShiranuiRemoteModal.create({
    $,
    TOKEN_KEY,
    apiFetch,
    connectSSE,
    escapeHtml,
    openModal,
    showToast,
    state,
  });
  // ------------------------------------------------------------------
  // SSE 实时推送
  // ------------------------------------------------------------------
  function connectSSE() {
    if (state.sse) {
      state.sse.close();
      state.sse = null;
    }
    const badge = $("#conn-badge");
    const url = state.token ? `/api/events?token=${encodeURIComponent(state.token)}` : "/api/events";
    const es = new EventSource(url);
    state.sse = es;

    es.onopen = () => {
      badge.textContent = "已连接";
      badge.classList.remove("offline");
    };

    es.addEventListener("state", (ev) => {
      try { renderState(JSON.parse(ev.data)); } catch {}
    });

    es.addEventListener("log", (ev) => {
      try { appendLogLine(JSON.parse(ev.data)); } catch {}
    });

    es.onerror = () => {
      badge.textContent = "重连中...";
      badge.classList.add("offline");
      es.close();
      state.sse = null;
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = setTimeout(() => {
        apiFetch("/api/state")
          .then((snap) => {
            renderState(snap);
            connectSSE();
          })
          .catch(() => {});
      }, 2500);
    };
  }

  // ------------------------------------------------------------------
  // 事件绑定
  // ------------------------------------------------------------------
  function bindEvents() {
    $$(".nav-item[data-view], .mobile-tab[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    $$(".pill-tab[data-overview-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchOverviewTab(btn.dataset.overviewTab));
    });

    // 外观选择浮层
    const lookBtn = $("#btn-look-picker");
    const lookPop = $("#look-popover");
    lookBtn?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const open = lookPop.classList.toggle("hidden");
      lookBtn.setAttribute("aria-expanded", open ? "false" : "true");
    });
    $$(".look-option[data-look-set]").forEach((opt) => {
      opt.addEventListener("click", () => {
        applyLook(opt.dataset.lookSet);
        lookPop.classList.add("hidden");
        lookBtn?.setAttribute("aria-expanded", "false");
      });
    });
    document.addEventListener("click", () => {
      if (lookPop && !lookPop.classList.contains("hidden")) {
        lookPop.classList.add("hidden");
        lookBtn?.setAttribute("aria-expanded", "false");
      }
      hideContextMenu();
    });
    $("#btn-mobile-look")?.addEventListener("click", () => {
      const nextIdx = (LOOK_ORDER.indexOf(state.look) + 1) % LOOK_ORDER.length;
      const nextKey = LOOK_ORDER[nextIdx];
      applyLook(nextKey);
      showToast(`外观：${LOOKS[nextKey].label}`);
    });

    $("#btn-open-remote")?.addEventListener("click", openRemoteModal);
    $("#btn-mobile-remote")?.addEventListener("click", openRemoteModal);

    $$("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    $$(".modal-backdrop").forEach((backdrop) => {
      backdrop.addEventListener("click", (ev) => {
        if (ev.target === backdrop && backdrop.id !== "modal-auth") {
          closeModal(backdrop.id);
        }
      });
    });

    $("#btn-open-docs").addEventListener("click", openDocsDrawer);
    $("#btn-close-docs").addEventListener("click", closeDocsDrawer);
    $("#docs-search-input")?.addEventListener("input", (ev) => {
      renderDocsDrawer(ev.target.value || "");
    });
    $("#drawer-docs").addEventListener("click", (ev) => {
      if (ev.target.id === "drawer-docs") closeDocsDrawer();
    });

    $$(".seg-btn[data-profile]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const snap = await apiFetch("/api/schedule", {
            method: "PUT",
            body: JSON.stringify({ profile: btn.dataset.profile }),
          });
          renderState(snap);
          showToast(`已切换至「${snap.schedule_profile_label}」模式`);
        } catch (err) {
          showToast(err.message);
        }
      });
    });

    $("#btn-start-stop").addEventListener("click", async () => {
      const running = Boolean(state.snapshot?.is_running);
      try {
        const snap = await apiFetch(running ? "/api/control/stop" : "/api/control/start", {
          method: "POST",
        });
        renderState(snap);
        showToast(running ? "已发送停止信号" : "已启动");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#btn-pause").addEventListener("click", async () => {
      const paused = Boolean(state.snapshot?.is_paused);
      try {
        const snap = await apiFetch(paused ? "/api/control/resume" : "/api/control/pause", {
          method: "POST",
        });
        renderState(snap);
        showToast(paused ? "已恢复执行" : "已暂停执行");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#chk-return-courtyard").addEventListener("change", async (ev) => {
      try {
        const snap = await apiFetch("/api/queue/options", {
          method: "PUT",
          body: JSON.stringify({ return_to_courtyard: ev.target.checked }),
        });
        renderState(snap);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#btn-clear-queue").addEventListener("click", async () => {
      try {
        const snap = await apiFetch("/api/queue", { method: "DELETE" });
        renderState(snap);
        showToast("已清空队列");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#btn-quick-new-script")?.addEventListener("click", () => {
      switchView("scripts");
      startNewScript();
    });

    // 自然语言任务编辑工作台（由 nl_studio.js 提供）
    window.ShiranuiNL.init({
      $,
      $$,
      addTaskToQueue,
      apiFetch,
      escapeHtml,
      loadScripts,
      showToast,
      state,
      switchView,
    });

    // 任务参数弹层保存 / 再加一项
    $("#btn-cfg-save").addEventListener("click", async () => {
      const taskType = state.modalTaskType;
      if (!taskType) return;
      const config = collectTaskConfig(taskType);
      if (taskType === "equip_souls" && !config.team_name) {
        showToast("请填写阵容名称");
        $("#f-team")?.focus();
        return;
      }
      savePreset(taskType, config);
      try {
        let snap;
        if (state.modalEditIndex !== null) {
          snap = await apiFetch(`/api/queue/tasks/${state.modalEditIndex}`, {
            method: "PUT",
            body: JSON.stringify({ task_type: taskType, config }),
          });
          showToast("已更新任务参数");
        } else {
          snap = await apiFetch("/api/queue/tasks", {
            method: "POST",
            body: JSON.stringify({ task_type: taskType, config }),
          });
          showToast("已加入执行顺序");
        }
        renderState(snap);
        closeModal("modal-task-config");
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#btn-cfg-add-another").addEventListener("click", async () => {
      const taskType = state.modalTaskType;
      if (!taskType) return;
      const config = collectTaskConfig(taskType);
      savePreset(taskType, config);
      try {
        const snap = await apiFetch("/api/queue/tasks", {
          method: "POST",
          body: JSON.stringify({ task_type: taskType, config }),
        });
        renderState(snap);
        closeModal("modal-task-config");
        showToast("已再加一项到执行顺序");
      } catch (err) {
        showToast(err.message);
      }
    });

    // 脚本工坊与 Vim 模式
    $("#btn-new-script").addEventListener("click", startNewScript);
    $("#btn-insert-template")?.addEventListener("click", insertDefaultTemplate);
    $("#script-hint-text")?.addEventListener("click", jumpToFirstDiagnostic);

    const ta = $("#script-code-input");
    const syncVimUi = ({ enabled, mode, pending, visualLinewise }) => {
      const badge = $("#vim-mode-badge");
      const btn = $("#btn-toggle-vim");
      const shell = $("#code-editor-shell");
      if (btn) btn.textContent = enabled ? "Vim: ON" : "Vim: OFF";
      if (!enabled) {
        if (badge) {
          badge.textContent = "STD";
          badge.className = "vim-badge mode-std mono";
        }
        if (shell) shell.className = "code-editor-shell";
        return;
      }
      const label = mode === "VISUAL" ? (visualLinewise ? "V-LINE" : "VISUAL") : mode;
      if (badge) {
        badge.textContent = pending ? `${label} (${pending})` : label;
        const cls = mode === "INSERT" ? "mode-insert" : mode === "VISUAL" ? "mode-visual" : "mode-normal";
        badge.className = `vim-badge ${cls} mono`;
      }
      if (shell) {
        const sCls = mode === "INSERT" ? "vim-insert" : mode === "VISUAL" ? "vim-visual" : "vim-normal";
        shell.className = `code-editor-shell ${sCls}`;
      }
    };

    $("#editor-font-select")?.addEventListener("change", (ev) => {
      localStorage.setItem(EDITOR_FONT_KEY, ev.target.value);
      applyEditorTypography();
      syncCodeEditorVisuals({ scrollIntoView: true });
    });
    $("#btn-font-dec")?.addEventListener("click", () => {
      const cur = Number(localStorage.getItem(EDITOR_SIZE_KEY)) || 13;
      localStorage.setItem(EDITOR_SIZE_KEY, String(Math.max(11, cur - 1)));
      applyEditorTypography();
      syncCodeEditorVisuals({ scrollIntoView: true });
    });
    $("#btn-font-inc")?.addEventListener("click", () => {
      const cur = Number(localStorage.getItem(EDITOR_SIZE_KEY)) || 13;
      localStorage.setItem(EDITOR_SIZE_KEY, String(Math.min(22, cur + 1)));
      applyEditorTypography();
      syncCodeEditorVisuals({ scrollIntoView: true });
    });

    // ------------------------------------------------------------------
    // 居中悬浮命令/搜索面板（: / ?）与标准 IDE 辅助编辑
    // ------------------------------------------------------------------
    const cmdBarEl = $("#editor-cmd-bar");
    const cmdPrefixEl = $("#editor-cmd-prefix");
    const cmdInputEl = $("#editor-cmd-input");
    const cmdHintEl = $("#editor-cmd-hint");

    const replaceTextareaRange = (start, end, text, selStart = start + text.length, selEnd = selStart) => {
      ta.focus();
      ta.setSelectionRange(start, end);
      let applied = false;
      try {
        applied = document.execCommand("insertText", false, text);
      } catch {
        applied = false;
      }
      if (!applied) {
        ta.value = ta.value.slice(0, start) + text + ta.value.slice(end);
      }
      ta.setSelectionRange(selStart, selEnd);
      syncCodeEditorVisuals({ scrollIntoView: true });
      scheduleLiveValidate(false);
    };

    const getLineBounds = (val, start, end) => {
      const lineStart = val.lastIndexOf("\n", Math.max(0, start - 1)) + 1;
      let adjEnd = end;
      if (adjEnd > start && val[adjEnd - 1] === "\n") adjEnd -= 1;
      let lineEnd = val.indexOf("\n", adjEnd);
      if (lineEnd === -1) lineEnd = val.length;
      return { lineStart, lineEnd };
    };

    const computeSearchMatches = (query) => {
      if (!query) return [];
      const text = ta.value;
      const smartCase = /[A-Z]/.test(query);
      const hay = smartCase ? text : text.toLowerCase();
      const needle = smartCase ? query : query.toLowerCase();
      const matches = [];
      const lines = text.split("\n");
      const lineStarts = [];
      let acc = 0;
      for (const l of lines) {
        lineStarts.push(acc);
        acc += l.length + 1;
      }
      let idx = 0;
      let rowHint = 0;
      while (idx <= hay.length - needle.length) {
        const found = hay.indexOf(needle, idx);
        if (found === -1) break;
        while (rowHint + 1 < lineStarts.length && lineStarts[rowHint + 1] <= found) {
          rowHint += 1;
        }
        const col = found - lineStarts[rowHint];
        matches.push({
          start: found,
          end: found + needle.length,
          row: rowHint,
          col,
          endCol: col + needle.length,
        });
        idx = found + Math.max(1, needle.length);
      }
      return matches;
    };

    const clearSearch = () => {
      state.search.query = "";
      state.search.matches = [];
      state.search.activeIndex = -1;
      syncCodeEditorVisuals();
    };

    const centerCursorInViewport = () => {
      const { row } = getCursorRowCol(ta);
      const style = getComputedStyle(ta);
      const padTop = parseFloat(style.paddingTop) || 2;
      const fontSize = parseFloat(style.fontSize) || 13;
      const computedLh = parseFloat(style.lineHeight);
      const lineHeight = Number.isFinite(computedLh) ? computedLh : fontSize * 1.42;
      const target = padTop + row * lineHeight - ta.clientHeight / 2 + lineHeight / 2;
      ta.scrollTop = Math.max(0, target);
      syncCodeScroll();
    };

    const jumpToSearchMatch = (idx, { focusEditor = false } = {}) => {
      const matches = state.search.matches;
      if (!matches.length) return;
      const safeIdx = ((idx % matches.length) + matches.length) % matches.length;
      state.search.activeIndex = safeIdx;
      const m = matches[safeIdx];
      if (focusEditor) ta.focus();
      ta.setSelectionRange(m.start, m.start);
      syncCodeEditorVisuals({ scrollIntoView: true });
    };

    const updateLiveSearch = (query, forward = true) => {
      state.search.query = query;
      state.search.forward = forward;
      state.search.matches = computeSearchMatches(query);
      const matches = state.search.matches;
      if (!query) {
        state.search.activeIndex = -1;
        if (cmdHintEl) cmdHintEl.textContent = "Enter 跳转 · Esc 取消";
        syncCodeEditorVisuals();
        return;
      }
      if (!matches.length) {
        state.search.activeIndex = -1;
        if (cmdHintEl) cmdHintEl.textContent = "无匹配";
        syncCodeEditorVisuals();
        return;
      }
      const curPos = ta.selectionStart || 0;
      let targetIdx = 0;
      if (forward) {
        const next = matches.findIndex((m) => m.start >= curPos);
        targetIdx = next !== -1 ? next : 0;
      } else {
        let prev = -1;
        for (let i = matches.length - 1; i >= 0; i--) {
          if (matches[i].start <= curPos) { prev = i; break; }
        }
        targetIdx = prev !== -1 ? prev : matches.length - 1;
      }
      state.search.activeIndex = targetIdx;
      if (cmdHintEl) cmdHintEl.textContent = `${targetIdx + 1}/${matches.length}`;
      const m = matches[targetIdx];
      ta.setSelectionRange(m.start, m.start);
      syncCodeEditorVisuals({ scrollIntoView: true });
    };

    const stepSearch = (reverse = false) => {
      if (!state.search.query) {
        showToast("暂无搜索词，可按 / 搜索");
        return;
      }
      state.search.matches = computeSearchMatches(state.search.query);
      const matches = state.search.matches;
      if (!matches.length) {
        showToast(`未找到：${state.search.query}`);
        return;
      }
      const dir = (state.search.forward ? 1 : -1) * (reverse ? -1 : 1);
      const curPos = ta.selectionStart || 0;
      let nextIdx = state.search.activeIndex;
      if (nextIdx < 0 || nextIdx >= matches.length || matches[nextIdx].start !== curPos) {
        if (dir > 0) {
          nextIdx = matches.findIndex((m) => m.start > curPos);
          if (nextIdx === -1) nextIdx = 0;
        } else {
          nextIdx = -1;
          for (let i = matches.length - 1; i >= 0; i--) {
            if (matches[i].start < curPos) { nextIdx = i; break; }
          }
          if (nextIdx === -1) nextIdx = matches.length - 1;
        }
      } else {
        nextIdx = (nextIdx + dir + matches.length) % matches.length;
      }
      jumpToSearchMatch(nextIdx, { focusEditor: true });
    };

    const searchWordUnderCursor = (word, forward = true) => {
      if (!word) return;
      state.search.query = word;
      state.search.forward = forward;
      state.search.matches = computeSearchMatches(word);
      if (!state.search.matches.length) return;
      stepSearch(false);
    };

    const openCommandBar = (prefix = ":", initialText = "") => {
      if (!cmdBarEl || !cmdInputEl) return;
      hideCompletions();
      hideHoverCard();
      state.cmdBar.open = true;
      state.cmdBar.prefix = prefix;
      state.cmdBar.historyIndex = state.cmdBar.history.length;
      if (cmdPrefixEl) cmdPrefixEl.textContent = prefix;
      cmdInputEl.value = initialText;
      if (prefix === ":") {
        cmdInputEl.placeholder = "w 保存 · wq · 42 跳行 · %s/旧/新/g · noh";
        if (cmdHintEl) cmdHintEl.textContent = "Enter 执行 · Esc 关闭";
      } else if (prefix === "/") {
        cmdInputEl.placeholder = "向下搜索（支持智能大小写）";
        if (cmdHintEl) cmdHintEl.textContent = "Enter 跳转 · Esc 取消";
      } else {
        cmdInputEl.placeholder = "向上搜索（支持智能大小写）";
        if (cmdHintEl) cmdHintEl.textContent = "Enter 跳转 · Esc 取消";
      }
      cmdBarEl.classList.remove("hidden");
      cmdInputEl.focus();
      if (initialText) {
        cmdInputEl.select();
        if (prefix === "/" || prefix === "?") {
          updateLiveSearch(initialText, prefix === "/");
        }
      }
    };

    const closeCommandBar = ({ refocusEditor = true } = {}) => {
      if (!cmdBarEl) return;
      state.cmdBar.open = false;
      cmdBarEl.classList.add("hidden");
      if (refocusEditor) {
        ta.focus();
        syncCodeEditorVisuals({ scrollIntoView: true });
      }
    };

    const jumpEditorToLine = (lineNumber) => {
      if (state.vim) {
        state.vim.jumpToLine(lineNumber);
        return;
      }
      const lines = ta.value.split("\n");
      const target = Math.max(1, Math.min(lines.length, Number(lineNumber) || 1)) - 1;
      let pos = 0;
      for (let i = 0; i < target; i++) pos += lines[i].length + 1;
      ta.focus();
      ta.setSelectionRange(pos, pos);
      syncCodeEditorVisuals({ scrollIntoView: true });
    };

    const executeExCommand = async (rawCmd) => {
      const cmd = String(rawCmd || "").trim();
      closeCommandBar({ refocusEditor: true });
      if (!cmd) return;
      if (state.cmdBar.history[state.cmdBar.history.length - 1] !== cmd) {
        state.cmdBar.history.push(cmd);
        if (state.cmdBar.history.length > 40) state.cmdBar.history.shift();
      }
      if (/^\d+$/.test(cmd)) {
        jumpEditorToLine(parseInt(cmd, 10));
        return;
      }
      if (cmd === "w" || cmd === "write") {
        await saveCurrentScript();
        return;
      }
      if (cmd === "wq" || cmd === "x" || cmd === "xit") {
        await saveCurrentScript();
        if (state.vim && state.vim.enabled) state.vim.setMode("NORMAL");
        return;
      }
      if (cmd === "q" || cmd === "quit") {
        ta.blur();
        showToast("已退出编辑焦点");
        return;
      }
      if (cmd === "q!" || cmd === "e!" || cmd === "edit!") {
        if (state.selectedScript) {
          selectScript(state.selectedScript);
          showToast("已放弃未保存修改");
        } else {
          ta.value = "";
          syncCodeEditorVisuals();
          showToast("已清空未保存内容");
        }
        return;
      }
      if (cmd === "noh" || cmd === "nohl" || cmd === "nohlsearch") {
        clearSearch();
        showToast("已清除搜索高亮");
        return;
      }
      if (cmd === "tpl" || cmd === "template") {
        insertDefaultTemplate();
        return;
      }
      if (cmd === "vim" || cmd === "set vim") {
        if (state.vim && !state.vim.enabled) toggleVimMode();
        return;
      }
      if (cmd === "novim" || cmd === "set novim") {
        if (state.vim && state.vim.enabled) toggleVimMode();
        return;
      }
      // 替换命令 :%s/old/new/g 或 :s/old/new/g（支持自定义分隔符如 #）
      const subMatch = cmd.match(/^(%)?s([^\w\s])(.+?)\2(.*?)(?:\2([gi]*))?$/);
      if (subMatch) {
        const isGlobalFile = Boolean(subMatch[1]);
        const pattern = subMatch[3];
        const replacement = subMatch[4];
        const flags = subMatch[5] || "";
        let re;
        try {
          re = new RegExp(pattern, flags);
        } catch (err) {
          showToast(`正则语法错误：${err.message}`);
          return;
        }
        state.vim?.pushUndo();
        let count = 0;
        if (isGlobalFile) {
          const nextVal = ta.value.replace(re, (...args) => {
            count += 1;
            return replacement;
          });
          if (count > 0) {
            ta.value = nextVal;
            syncCodeEditorVisuals({ scrollIntoView: true });
            scheduleLiveValidate(false);
          }
        } else {
          const { row } = getCursorRowCol(ta);
          const lines = ta.value.split("\n");
          lines[row] = (lines[row] || "").replace(re, (...args) => {
            count += 1;
            return replacement;
          });
          if (count > 0) {
            ta.value = lines.join("\n");
            syncCodeEditorVisuals({ scrollIntoView: true });
            scheduleLiveValidate(false);
          }
        }
        showToast(count > 0 ? `已替换 ${count} 处` : "未找到可替换内容");
        return;
      }
      showToast(`不支持的命令：:${cmd}`);
    };

    cmdInputEl?.addEventListener("input", () => {
      if (state.cmdBar.prefix === "/" || state.cmdBar.prefix === "?") {
        updateLiveSearch(cmdInputEl.value, state.cmdBar.prefix === "/");
      }
    });
    cmdInputEl?.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        if (state.cmdBar.prefix === "/" || state.cmdBar.prefix === "?") {
          clearSearch();
        }
        closeCommandBar({ refocusEditor: true });
        return;
      }
      if (ev.key === "Enter") {
        ev.preventDefault();
        ev.stopPropagation();
        if (state.cmdBar.prefix === ":") {
          executeExCommand(cmdInputEl.value);
        } else {
          const q = cmdInputEl.value;
          if (!q) {
            clearSearch();
            closeCommandBar({ refocusEditor: true });
          } else {
            if (!state.search.matches.length) {
              updateLiveSearch(q, state.cmdBar.prefix === "/");
            }
            closeCommandBar({ refocusEditor: true });
            if (state.search.matches.length && state.search.activeIndex >= 0) {
              jumpToSearchMatch(state.search.activeIndex, { focusEditor: true });
            }
          }
        }
        return;
      }
      if (state.cmdBar.prefix === ":" && (ev.key === "ArrowUp" || ev.key === "ArrowDown")) {
        ev.preventDefault();
        const hist = state.cmdBar.history;
        if (!hist.length) return;
        if (ev.key === "ArrowUp") {
          state.cmdBar.historyIndex = Math.max(0, state.cmdBar.historyIndex - 1);
        } else {
          state.cmdBar.historyIndex = Math.min(hist.length, state.cmdBar.historyIndex + 1);
        }
        cmdInputEl.value = hist[state.cmdBar.historyIndex] || "";
      }
    });
    cmdInputEl?.addEventListener("blur", () => {
      setTimeout(() => {
        if (state.cmdBar.open && document.activeElement !== cmdInputEl) {
          closeCommandBar({ refocusEditor: false });
        }
      }, 120);
    });

    if (window.OnmyojiVim) {
      state.vim = new window.OnmyojiVim.VimController(ta, {
        enabled: localStorage.getItem(VIM_KEY) !== "off",
        onModeChange: (info) => {
          hideHoverCard();
          syncVimUi(info);
          syncCodeEditorVisuals({ scrollIntoView: true });
        },
        onChange: () => {
          hideHoverCard();
          if (state.search.query) {
            state.search.matches = computeSearchMatches(state.search.query);
          }
          syncCodeEditorVisuals({ scrollIntoView: true });
          scheduleLiveValidate(false);
        },
        onCursorMove: () => {
          hideHoverCard();
          syncCodeEditorVisuals({ scrollIntoView: true });
        },
        onValidate: (immediate) => scheduleLiveValidate(Boolean(immediate)),
        onHideCompletions: hideCompletions,
        onOpenCommandBar: (prefix) => openCommandBar(prefix, ""),
        onSearchNext: (reverse) => stepSearch(Boolean(reverse)),
        onSearchWord: (word, forward) => searchWordUnderCursor(word, forward !== false),
        onClearSearch: clearSearch,
        onCenterCursor: centerCursorInViewport,
        onHover: showHoverAtCursor,
      });
    }

    const toggleVimMode = () => {
      if (!state.vim) return;
      const next = !state.vim.enabled;
      state.vim.setEnabled(next);
      localStorage.setItem(VIM_KEY, next ? "on" : "off");
      syncCodeEditorVisuals({ scrollIntoView: true });
      showToast(next ? "已开启 Vim 模式" : "已切换为常规编辑模式");
    };
    $("#btn-toggle-vim")?.addEventListener("click", toggleVimMode);

    ta.addEventListener("input", () => {
      hideHoverCard();
      if (state.search.query) {
        state.search.matches = computeSearchMatches(state.search.query);
      }
      syncCodeEditorVisuals({ scrollIntoView: true });
      scheduleLiveValidate(false);
      if (!state.vim || !state.vim.enabled || state.vim.mode === "INSERT") {
        requestCompletions(false, false);
      }
    });
    ta.addEventListener("scroll", () => {
      hideHoverCard();
      syncCodeScroll();
    });
    ta.addEventListener("mousemove", (ev) => {
      if (state.completions.open) {
        hideHoverCard();
        return;
      }
      const hit = getRowColFromPointer(ta, ev.clientX, ev.clientY);
      const info = hit ? lookupHoverAt(hit.row, hit.col) : null;
      const nextKey = hit && info ? makeHoverKey(hit.row, info) : "";
      const card = $("#editor-hover-card");
      const isVisible = Boolean(card && !card.classList.contains("hidden"));

      if (isVisible) {
        if (!info || nextKey !== state.hoverKey) {
          hideHoverCard();
        } else {
          clearTimeout(state.hoverTimer);
          return;
        }
      }

      clearTimeout(state.hoverTimer);
      if (!hit || !info) return;
      state.hoverTimer = setTimeout(() => {
        showHoverCard(info, hit.xInStage, hit.yInStage, hit.lineHeight, nextKey);
      }, 150);
    });
    ta.addEventListener("mouseleave", hideHoverCard);
    ta.addEventListener("click", () => {
      hideCompletions();
      hideHoverCard();
      if (state.vim && state.vim.enabled && state.vim.mode === "VISUAL") {
        state.vim.setMode("NORMAL");
      }
      syncCodeEditorVisuals({ scrollIntoView: true });
    });
    ta.addEventListener("keyup", (ev) => {
      if (
        ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"].includes(
          ev.key
        )
      ) {
        hideHoverCard();
        syncCodeEditorVisuals({ scrollIntoView: true });
      }
    });
    ta.addEventListener("focus", () => syncCodeEditorVisuals());
    ta.addEventListener("blur", () => {
      hideHoverCard();
      syncCodeEditorVisuals();
      setTimeout(hideCompletions, 120);
    });

    const AUTO_PAIRS = { "(": ")", "[": "]", "{": "}", '"': '"', "'": "'" };
    const CLOSING_CHARS = new Set([")", "]", "}", '"', "'"]);

    const toggleCommentForSelection = () => {
      const val = ta.value;
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const { lineStart, lineEnd } = getLineBounds(val, start, end);
      const block = val.slice(lineStart, lineEnd);
      const lines = block.split("\n");
      const nonEmpty = lines.filter((l) => l.trim().length > 0);
      const allCommented = nonEmpty.length > 0 && nonEmpty.every((l) => /^\s*#/.test(l));
      const nextLines = lines.map((l) => {
        if (!l.trim()) return l;
        if (allCommented) return l.replace(/^(\s*)#\s?/, "$1");
        const m = l.match(/^(\s*)(.*)$/);
        return `${m[1]}# ${m[2]}`;
      });
      const nextBlock = nextLines.join("\n");
      state.vim?.pushUndo();
      const delta = nextBlock.length - block.length;
      replaceTextareaRange(
        lineStart,
        lineEnd,
        nextBlock,
        start === end ? Math.max(lineStart, start + delta) : lineStart,
        start === end ? Math.max(lineStart, start + delta) : lineStart + nextBlock.length
      );
    };

    const indentOrOutdentSelection = (outdent) => {
      const val = ta.value;
      const start = ta.selectionStart;
      const end = ta.selectionEnd;
      const { lineStart, lineEnd } = getLineBounds(val, start, end);
      const block = val.slice(lineStart, lineEnd);
      const lines = block.split("\n");
      let firstDelta = 0;
      const nextLines = lines.map((l, idx) => {
        if (outdent) {
          const m = l.match(/^( {1,4}|\t)/);
          const removed = m ? m[1].length : 0;
          if (idx === 0) firstDelta = -removed;
          return l.slice(removed);
        }
        if (idx === 0) firstDelta = 4;
        return "    " + l;
      });
      const nextBlock = nextLines.join("\n");
      state.vim?.pushUndo();
      if (start === end) {
        const nextPos = Math.max(lineStart, start + firstDelta);
        replaceTextareaRange(lineStart, lineEnd, nextBlock, nextPos, nextPos);
      } else {
        replaceTextareaRange(lineStart, lineEnd, nextBlock, lineStart, lineStart + nextBlock.length);
      }
    };

    ta.addEventListener("keydown", (ev) => {
      if (
        ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"].includes(
          ev.key
        )
      ) {
        hideHoverCard();
      }
      const mod = ev.ctrlKey || ev.metaKey;
      const lowKey = ev.key.toLowerCase();

      if (mod && lowKey === "s") {
        ev.preventDefault();
        saveCurrentScript();
        return;
      }
      if (mod && lowKey === "f") {
        ev.preventDefault();
        const sel = ta.value.slice(ta.selectionStart, ta.selectionEnd);
        const initQ = sel && !sel.includes("\n") ? sel : state.search.query;
        openCommandBar("/", initQ);
        return;
      }
      if (mod && lowKey === "g") {
        ev.preventDefault();
        openCommandBar(":", "");
        return;
      }
      if (mod && ev.key === "/") {
        ev.preventDefault();
        toggleCommentForSelection();
        return;
      }
      if (ev.ctrlKey && ev.code === "Space") {
        ev.preventDefault();
        if (state.vim && state.vim.enabled && state.vim.mode !== "INSERT") {
          state.vim.setMode("INSERT");
        }
        requestCompletions(true, false);
        return;
      }
      if (state.completions.open) {
        const count = state.completions.items.length;
        if (ev.key === "ArrowDown") {
          ev.preventDefault();
          state.completions.activeIndex = (state.completions.activeIndex + 1) % count;
          renderCompletionPopup();
          return;
        }
        if (ev.key === "ArrowUp") {
          ev.preventDefault();
          state.completions.activeIndex = (state.completions.activeIndex - 1 + count) % count;
          renderCompletionPopup();
          return;
        }
        if (ev.key === "Tab" || ev.key === "Enter") {
          ev.preventDefault();
          acceptCompletion();
          return;
        }
        if (ev.key === "Escape") {
          ev.preventDefault();
          hideCompletions();
          return;
        }
      }
      if (state.vim && state.vim.handleKeyDown(ev)) return;

      // 以下为标准模式 & Vim INSERT 模式通用 IDE 快捷键
      // Tab / Shift+Tab（多行块缩进与反缩进）
      if (ev.key === "Tab") {
        ev.preventDefault();
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        if (ev.shiftKey || (start !== end && ta.value.slice(start, end).includes("\n"))) {
          indentOrOutdentSelection(ev.shiftKey);
        } else {
          replaceTextareaRange(start, end, "    ", start + 4, start + 4);
        }
        return;
      }
      // Cmd/Ctrl+] 缩进，Cmd/Ctrl+[ 反缩进
      if (mod && (ev.key === "]" || ev.key === "[")) {
        ev.preventDefault();
        indentOrOutdentSelection(ev.key === "[");
        return;
      }
      // Alt+Up/Down 移动当前行或选中行；Shift+Alt+Up/Down 复制行
      if (ev.altKey && !mod && (ev.key === "ArrowUp" || ev.key === "ArrowDown")) {
        ev.preventDefault();
        const val = ta.value;
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        const { lineStart, lineEnd } = getLineBounds(val, start, end);
        const block = val.slice(lineStart, lineEnd);
        if (ev.shiftKey) {
          const insertPos = ev.key === "ArrowDown" ? lineEnd : lineStart;
          const text = ev.key === "ArrowDown" ? "\n" + block : block + "\n";
          const nextStart = ev.key === "ArrowDown" ? lineEnd + 1 : lineStart;
          replaceTextareaRange(insertPos, insertPos, text, nextStart, nextStart + block.length);
          return;
        }
        if (ev.key === "ArrowUp") {
          if (lineStart === 0) return;
          const prevLineStart = val.lastIndexOf("\n", lineStart - 2) + 1;
          const prevLine = val.slice(prevLineStart, lineStart - 1);
          const replacement = block + "\n" + prevLine;
          const shift = prevLine.length + 1;
          replaceTextareaRange(prevLineStart, lineEnd, replacement, start - shift, end - shift);
        } else {
          if (lineEnd >= val.length) return;
          let nextLineEnd = val.indexOf("\n", lineEnd + 1);
          if (nextLineEnd === -1) nextLineEnd = val.length;
          const nextLine = val.slice(lineEnd + 1, nextLineEnd);
          const replacement = nextLine + "\n" + block;
          const shift = nextLine.length + 1;
          replaceTextareaRange(lineStart, nextLineEnd, replacement, start + shift, end + shift);
        }
        return;
      }
      // Cmd/Ctrl+Shift+D 复制当前行/选区
      if (mod && ev.shiftKey && lowKey === "d") {
        ev.preventDefault();
        const val = ta.value;
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        if (start !== end) {
          const sel = val.slice(start, end);
          replaceTextareaRange(end, end, sel, end, end + sel.length);
        } else {
          const { lineStart, lineEnd } = getLineBounds(val, start, end);
          const block = val.slice(lineStart, lineEnd);
          const offsetInLine = start - lineStart;
          replaceTextareaRange(lineEnd, lineEnd, "\n" + block, lineEnd + 1 + offsetInLine, lineEnd + 1 + offsetInLine);
        }
        return;
      }
      // Cmd/Ctrl+Shift+K 删除当前行/选区所在行
      if (mod && ev.shiftKey && lowKey === "k") {
        ev.preventDefault();
        const val = ta.value;
        const { lineStart, lineEnd } = getLineBounds(val, ta.selectionStart, ta.selectionEnd);
        let delStart = lineStart;
        let delEnd = lineEnd;
        if (delEnd < val.length) delEnd += 1;
        else if (delStart > 0) delStart -= 1;
        replaceTextareaRange(delStart, delEnd, "", delStart, delStart);
        return;
      }
      // Cmd/Ctrl+Enter 在下方插入新行；Cmd/Ctrl+Shift+Enter 在上方插入新行
      if (mod && ev.key === "Enter") {
        ev.preventDefault();
        const val = ta.value;
        const { lineStart, lineEnd } = getLineBounds(val, ta.selectionStart, ta.selectionEnd);
        const curLine = val.slice(lineStart, lineEnd);
        const baseIndent = curLine.match(/^\s*/)?.[0] || "";
        if (ev.shiftKey) {
          const ins = baseIndent + "\n";
          replaceTextareaRange(lineStart, lineStart, ins, lineStart + baseIndent.length, lineStart + baseIndent.length);
        } else {
          const codePart = curLine.split("#")[0].trimEnd();
          const nextIndent = codePart.endsWith(":") || codePart.endsWith("：") ? baseIndent + "    " : baseIndent;
          const ins = "\n" + nextIndent;
          replaceTextareaRange(lineEnd, lineEnd, ins, lineEnd + ins.length, lineEnd + ins.length);
        }
        return;
      }
      // Cmd/Ctrl+D 选中光标所在单词
      if (mod && !ev.shiftKey && lowKey === "d") {
        ev.preventDefault();
        const val = ta.value;
        if (ta.selectionStart === ta.selectionEnd) {
          let s = ta.selectionStart;
          let e = s;
          while (s > 0 && /[A-Za-z0-9_\u4e00-\u9fff]/.test(val[s - 1])) s -= 1;
          while (e < val.length && /[A-Za-z0-9_\u4e00-\u9fff]/.test(val[e])) e += 1;
          if (e > s) {
            ta.setSelectionRange(s, e);
            syncCodeEditorVisuals();
          }
        }
        return;
      }
      // 自动闭合括号与引号 / 跳过闭合字符 / 选中包裹
      if (!mod && !ev.altKey && ev.key.length === 1) {
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        const val = ta.value;
        const nextCh = val[end] || "";
        const prevCh = start > 0 ? val[start - 1] : "";
        if (start === end && CLOSING_CHARS.has(ev.key) && nextCh === ev.key) {
          ev.preventDefault();
          ta.setSelectionRange(start + 1, start + 1);
          syncCodeEditorVisuals({ scrollIntoView: true });
          return;
        }
        if (AUTO_PAIRS[ev.key]) {
          const closeCh = AUTO_PAIRS[ev.key];
          if (start !== end) {
            ev.preventDefault();
            const wrapped = ev.key + val.slice(start, end) + closeCh;
            replaceTextareaRange(start, end, wrapped, start + 1, end + 1);
            return;
          }
          const isQuote = ev.key === "'" || ev.key === '"';
          const allowAfterPrev =
            !isQuote ||
            !prevCh ||
            !/[A-Za-z0-9_]/.test(prevCh) ||
            ((prevCh === "f" || prevCh === "F") && !(start >= 2 && /[A-Za-z0-9_]/.test(val[start - 2])));
          const allowBeforeNext = !nextCh || /[\s)\]},.:;]/.test(nextCh);
          if (allowAfterPrev && allowBeforeNext) {
            ev.preventDefault();
            replaceTextareaRange(start, end, ev.key + closeCh, start + 1, start + 1);
            return;
          }
        }
      }
      // 智能 Backspace：成对删除空括号/引号，或整格退缩 4 空格
      if (ev.key === "Backspace" && !mod && !ev.altKey && ta.selectionStart === ta.selectionEnd) {
        const pos = ta.selectionStart;
        const val = ta.value;
        if (pos > 0 && AUTO_PAIRS[val[pos - 1]] && AUTO_PAIRS[val[pos - 1]] === val[pos]) {
          ev.preventDefault();
          replaceTextareaRange(pos - 1, pos + 1, "", pos - 1, pos - 1);
          return;
        }
        const lineStart = val.lastIndexOf("\n", pos - 1) + 1;
        const beforeOnLine = val.slice(lineStart, pos);
        if (beforeOnLine.length >= 4 && /^ +$/.test(beforeOnLine)) {
          ev.preventDefault();
          const removeCount = beforeOnLine.length % 4 || 4;
          replaceTextareaRange(pos - removeCount, pos, "", pos - removeCount, pos - removeCount);
          return;
        }
      }
      // 回车智能缩进（冒号后自动 +4 空格）
      if (ev.key === "Enter") {
        ev.preventDefault();
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        const before = ta.value.slice(0, start);
        const curLine = before.split("\n").pop() || "";
        const baseIndent = curLine.match(/^\s*/)?.[0] || "";
        const codePart = curLine.split("#")[0].trimEnd();
        const nextIndent = codePart.endsWith(":") || codePart.endsWith("：") ? baseIndent + "    " : baseIndent;
        const insertion = "\n" + nextIndent;
        replaceTextareaRange(start, end, insertion, start + insertion.length, start + insertion.length);
      }
    });

    $("#btn-save-script").addEventListener("click", saveCurrentScript);
    $("#btn-delete-script").addEventListener("click", () => deleteScriptByName(state.selectedScript));

    // 日志事件
    $("#log-level-select").addEventListener("change", loadLogs);
    $("#log-search-input").addEventListener("input", renderFilteredLogs);
    $("#btn-copy-logs").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText($("#logs-container").innerText || "");
        showToast("已复制当前日志");
      } catch {
        showToast("复制失败");
      }
    });
    $("#btn-clear-logs").addEventListener("click", async () => {
      try {
        await apiFetch("/api/logs", { method: "DELETE" });
        state.logs = [];
        $("#logs-container").innerHTML = "";
        showToast("已清空日志");
      } catch (err) {
        showToast(err.message);
      }
    });

    // 鉴权弹窗
    $("#btn-submit-token").addEventListener("click", async () => {
      const tok = $("#auth-token-input").value.trim();
      if (!tok) return;
      state.token = tok;
      localStorage.setItem(TOKEN_KEY, tok);
      try {
        const snap = await apiFetch("/api/state");
        closeModal("modal-auth");
        renderState(snap);
        connectSSE();
        showToast("远程配对成功");
      } catch (err) {
        showToast(err.message);
      }
    });

    // 全局快捷键
    document.addEventListener("keydown", (ev) => {
      const tag = (ev.target?.tagName || "").toLowerCase();
      const inInput = tag === "input" || tag === "textarea" || tag === "select";
      if (ev.key === "F1") {
        ev.preventDefault();
        if ($("#drawer-docs").classList.contains("hidden")) openDocsDrawer();
        else closeDocsDrawer();
        return;
      }
      if (ev.key === "F2") {
        const scriptsActive = $("#view-scripts")?.classList.contains("active");
        if (scriptsActive || ev.target === ta) {
          ev.preventDefault();
          toggleVimMode();
          return;
        }
      }
      if (ev.key === "Escape") {
        const ctxMenu = $("#context-menu");
        if (ctxMenu && !ctxMenu.classList.contains("hidden")) {
          hideContextMenu();
          return;
        }
        if (state.cmdBar.open) {
          closeCommandBar({ refocusEditor: true });
          return;
        }
        const hoverCard = $("#editor-hover-card");
        if (hoverCard && !hoverCard.classList.contains("hidden")) {
          hideHoverCard();
          return;
        }
        if (!$("#drawer-docs").classList.contains("hidden")) closeDocsDrawer();
        closeModal("modal-remote");
        closeModal("modal-task-config");
        return;
      }
      if (!inInput) {
        if (ev.key === "1") switchView("overview");
        else if (ev.key === "2") switchView("scripts");
        else if (ev.key === "3") switchView("logs");
      }
    });

    window.addEventListener("resize", () => {
      syncNavIndicator();
      hideContextMenu();
    });
    window.addEventListener("blur", hideContextMenu);
    document.addEventListener(
      "scroll",
      (ev) => {
        const menu = $("#context-menu");
        if (menu && !menu.classList.contains("hidden") && !menu.contains(ev.target)) {
          hideContextMenu();
        }
      },
      true
    );
  }

  async function bootstrap() {
    initToken();
    loadPresets();
    applyLook(localStorage.getItem(LOOK_KEY) || "glacier");
    applyEditorTypography();
    bindEvents();
    syncNavIndicator();
    renderTaskGrids([], false);
    syncCodeEditorVisuals();

    try {
      const [meta, snap, scriptsData] = await Promise.all([
        apiFetch("/api/meta").catch(() => null),
        apiFetch("/api/state"),
        apiFetch("/api/scripts").catch(() => ({ scripts: [], default_template: "" })),
      ]);
      if (meta) {
        state.meta = Object.assign(state.meta, meta);
        if (meta.log_file) $("#log-file-hint").textContent = meta.log_file;
      }
      state.scripts = scriptsData.scripts || [];
      state.defaultTemplate = scriptsData.default_template || "";
      renderState(snap);
      connectSSE();
    } catch {
      // 401 时已自动弹出远程配对验证框
    }
  }

  bootstrap();
})();
