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
  // 任务参数配置弹层（完整 TUI 参数对齐）
  // ------------------------------------------------------------------
  function bonusCheckboxesHtml(includeSoul, includeAwakening, selected = []) {
    const set = new Set(selected || []);
    const chips = [];
    if (includeSoul) chips.push(["soul", "御魂"]);
    if (includeAwakening) chips.push(["awakening", "觉醒"]);
    chips.push(
      ["coin50", "金币50%"],
      ["coin100", "金币100%"],
      ["exp100", "经验100%"],
      ["exp50", "经验50%"]
    );
    return `
      <div>
        <div class="chip-group-label">自动加成</div>
        <div class="chip-row">
          ${chips
            .map(
              ([val, label]) => `
            <label class="toggle-chip">
              <input type="checkbox" data-bonus="${val}" ${set.has(val) ? "checked" : ""} />
              <span>${label}</span>
            </label>`
            )
            .join("")}
        </div>
      </div>
    `;
  }

  function renderSoulStageOptions(dungeonVal, currentStage) {
    const dungeons = state.meta.soul_dungeons || DEFAULT_SOUL_DUNGEONS;
    const found = dungeons.find((d) => d.value === dungeonVal) || dungeons[0];
    const stages = found?.stages || [];
    const target = currentStage || found?.default_stage || "";
    const sel = $("#f-stage");
    if (!sel) return;
    sel.innerHTML = stages
      .map(
        (s) =>
          `<option value="${escapeHtml(s.value)}" ${s.value === target ? "selected" : ""}>${escapeHtml(s.label)}</option>`
      )
      .join("");
  }

  function renderTaskForm(rawType, presetConfig = null) {
    const box = $("#dynamic-task-fields");
    const cfg = presetConfig || {};

    if (rawType === "exploration") {
      const buffs = new Set(cfg.target_buffs || []);
      const diff = cfg.difficulty === "普通" ? "普通" : "困难";
      const chapters = cfg.max_chapters ?? 2;
      const maxStamina = cfg.max_stamina_consume ?? "";
      const stopFull = cfg.stop_on_realm_tickets_full ?? true;
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>章节难度</span>
            <select id="f-difficulty" class="glass-select">
              <option value="困难" ${diff === "困难" ? "selected" : ""}>困难</option>
              <option value="普通" ${diff === "普通" ? "selected" : ""}>普通</option>
            </select>
          </label>
          <label class="field"><span>刷取轮数（0=不限）</span>
            <input id="f-chapters" class="glass-input" type="number" min="0" value="${chapters}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>体力上限</span>
            <input id="f-max-stamina" class="glass-input" type="number" min="1" placeholder="留空不限" value="${maxStamina}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="glass-input" placeholder="如：分组/阵容 或 阵容名" value="${escapeHtml(cfg.preset_team || "")}" />
          </label>
        </div>
        <div>
          <div class="chip-group-label">目标怪 Buff（不选则全打）</div>
          <div class="chip-row">
            <label class="toggle-chip"><input type="checkbox" data-buff="经验" ${buffs.has("经验") ? "checked" : ""} /><span>经验</span></label>
            <label class="toggle-chip"><input type="checkbox" data-buff="金币" ${buffs.has("金币") ? "checked" : ""} /><span>金币</span></label>
            <label class="toggle-chip"><input type="checkbox" data-buff="掉落" ${buffs.has("掉落") ? "checked" : ""} /><span>掉落</span></label>
          </div>
        </div>
        ${bonusCheckboxesHtml(false, false, cfg.bonuses)}
        <div class="chip-row">
          <label class="toggle-chip">
            <input type="checkbox" id="f-stop-tickets" ${stopFull ? "checked" : ""} />
            <span>突破券满（30/30）自动停止</span>
          </label>
        </div>
      `;
    } else if (rawType === "realm_raid") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>刷取轮数（0=清光突破券）</span>
            <input id="f-rounds" class="glass-input" type="number" min="0" value="${cfg.max_rounds ?? 0}" />
          </label>
          <label class="field"><span>同人最多尝试次数</span>
            <input id="f-attempts" class="glass-input" type="number" min="1" max="5" value="${cfg.max_attempts_per_target ?? 2}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>最少留券</span>
            <input id="f-min-tickets" class="glass-input" type="number" min="0" value="${cfg.min_tickets ?? 1}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="glass-input" placeholder="如：分组/阵容 或 阵容名" value="${escapeHtml(cfg.preset_team || "")}" />
          </label>
        </div>
        ${bonusCheckboxesHtml(false, false, cfg.bonuses)}
        <div class="chip-row">
          <label class="toggle-chip">
            <input type="checkbox" id="f-refresh-fail" ${(cfg.refresh_on_target_failed ?? true) ? "checked" : ""} />
            <span>达重试上限自动刷新</span>
          </label>
        </div>
      `;
    } else if (rawType === "soul_zone") {
      const dungeons = state.meta.soul_dungeons || DEFAULT_SOUL_DUNGEONS;
      const dungeonVal = cfg.dungeon || "八岐大蛇";
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>御魂副本</span>
            <select id="f-dungeon" class="glass-select">
              ${dungeons
                .map(
                  (d) =>
                    `<option value="${escapeHtml(d.value)}" ${d.value === dungeonVal ? "selected" : ""}>${escapeHtml(d.label)}</option>`
                )
                .join("")}
            </select>
          </label>
          <label class="field"><span>目标层数</span>
            <select id="f-stage" class="glass-select"></select>
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>刷取场数（0=不限）</span>
            <input id="f-battles" class="glass-input" type="number" min="0" value="${cfg.max_battles ?? 20}" />
          </label>
          <label class="field"><span>体力上限</span>
            <input id="f-max-stamina" class="glass-input" type="number" min="1" placeholder="留空不限" value="${cfg.max_stamina_consume ?? ""}" />
          </label>
        </div>
        <label class="field"><span>使用阵容</span>
          <input id="f-preset-team" class="glass-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
        </label>
        ${bonusCheckboxesHtml(true, false, cfg.bonuses)}
        <div class="chip-row">
          <label class="toggle-chip">
            <input type="checkbox" id="f-stop-storage" ${(cfg.stop_on_storage_full ?? true) ? "checked" : ""} />
            <span>御魂满仓自动停止</span>
          </label>
        </div>
      `;
      renderSoulStageOptions(dungeonVal, cfg.stage);
      $("#f-dungeon")?.addEventListener("change", (ev) => {
        renderSoulStageOptions(ev.target.value, "");
      });
    } else if (rawType === "awakening_zone") {
      const stages = state.meta.awakening_stages || DEFAULT_AWAKENING_STAGES;
      const dungeonVal = cfg.dungeon || "火麒麟";
      const stageVal = cfg.stage || "拾层";
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>目标麒麟</span>
            <select id="f-dungeon" class="glass-select">
              ${["火麒麟", "风麒麟", "水麒麟", "雷麒麟"]
                .map((d) => `<option value="${d}" ${d === dungeonVal ? "selected" : ""}>${d}</option>`)
                .join("")}
            </select>
          </label>
          <label class="field"><span>目标层数</span>
            <select id="f-stage" class="glass-select">
              ${stages
                .map(
                  (s) =>
                    `<option value="${escapeHtml(s.value)}" ${s.value === stageVal ? "selected" : ""}>${escapeHtml(s.label)}</option>`
                )
                .join("")}
            </select>
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>刷取场数（0=不限）</span>
            <input id="f-battles" class="glass-input" type="number" min="0" value="${cfg.max_battles ?? 20}" />
          </label>
          <label class="field"><span>体力上限</span>
            <input id="f-max-stamina" class="glass-input" type="number" min="1" placeholder="留空不限" value="${cfg.max_stamina_consume ?? ""}" />
          </label>
        </div>
        <label class="field"><span>使用阵容</span>
          <input id="f-preset-team" class="glass-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
        </label>
        ${bonusCheckboxesHtml(false, true, cfg.bonuses)}
      `;
    } else if (rawType === "wanted_quests") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>最多悬赏数（1~4）</span>
            <input id="f-bounties" class="glass-input" type="number" min="1" max="10" value="${cfg.max_bounties ?? 4}" />
          </label>
          <label class="field"><span>总战斗上限（0=不限）</span>
            <input id="f-battles" class="glass-input" type="number" min="0" value="${cfg.max_battles ?? 0}" />
          </label>
        </div>
        <label class="field"><span>使用阵容</span>
          <input id="f-preset-team" class="glass-input" placeholder="留空沿用各副本当前阵容" value="${escapeHtml(cfg.preset_team || "")}" />
        </label>
        <div class="chip-row">
          <label class="toggle-chip">
            <input type="checkbox" id="f-skip-demon" ${(cfg.skip_demon_seal ?? true) ? "checked" : ""} />
            <span>跳过妖气封印</span>
          </label>
          <label class="toggle-chip">
            <input type="checkbox" id="f-allow-ticket" ${(cfg.allow_challenge_ticket ?? true) ? "checked" : ""} />
            <span>允许式神挑战券</span>
          </label>
        </div>
      `;
    } else if (rawType === "secret_zone") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>秘闻名称</span>
            <input id="f-zone-name" class="glass-input" placeholder="留空=左上每周百战/竞速" value="${escapeHtml(cfg.zone_name || "")}" />
          </label>
          <label class="field"><span>目标层数</span>
            <input id="f-stage" class="glass-input" placeholder="留空=当前高亮层(壹~拾)" value="${escapeHtml(cfg.stage || "")}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>战斗次数（0=不限）</span>
            <input id="f-battles" class="glass-input" type="number" min="0" value="${cfg.max_battles ?? 10}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="glass-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
          </label>
        </div>
        <div class="chip-row">
          <label class="toggle-chip">
            <input type="checkbox" id="f-stop-defeat" ${(cfg.stop_on_defeat ?? true) ? "checked" : ""} />
            <span>战败即停止</span>
          </label>
        </div>
      `;
    } else if (rawType === "shikigami_challenge") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>章节名称</span>
            <input id="f-chapter-name" class="glass-input" placeholder="留空=当前章节(如:第五章)" value="${escapeHtml(cfg.chapter_name || "")}" />
          </label>
          <label class="field"><span>式神名称</span>
            <input id="f-shiki-name" class="glass-input" placeholder="留空=当前选中式神" value="${escapeHtml(cfg.shikigami_name || "")}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>挑战次数</span>
            <input id="f-battles" class="glass-input" type="number" min="0" value="${cfg.max_battles ?? 1}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="glass-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
          </label>
        </div>
      `;
    } else if (rawType === "equip_souls") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>分组名称</span>
            <input id="f-group" class="glass-input" placeholder="留空=当前分组(如:常用/御魂)" value="${escapeHtml(cfg.group_name || "")}" />
          </label>
          <label class="field"><span>阵容名称（必填）</span>
            <input id="f-team" class="glass-input" placeholder="如：常用输出/魂土" value="${escapeHtml(cfg.team_name || "")}" />
          </label>
        </div>
      `;
    }
  }

  function collectCheckedValues(attr) {
    return Array.from(document.querySelectorAll(`[${attr}]:checked`)).map((el) =>
      el.getAttribute(attr)
    );
  }

  function collectTaskConfig(rawType) {
    const config = {};
    const maxStaminaRaw = $("#f-max-stamina")?.value?.trim();
    const maxStamina = maxStaminaRaw ? Number(maxStaminaRaw) : null;
    const presetTeam = ($("#f-preset-team")?.value || "").trim();

    if (rawType === "exploration") {
      config.difficulty = $("#f-difficulty")?.value || "困难";
      config.max_chapters = Number($("#f-chapters")?.value || 0);
      config.max_stamina_consume = maxStamina;
      config.target_buffs = collectCheckedValues("data-buff");
      config.preset_team = presetTeam;
      config.bonuses = collectCheckedValues("data-bonus");
      config.stop_on_realm_tickets_full = Boolean($("#f-stop-tickets")?.checked);
    } else if (rawType === "realm_raid") {
      config.max_rounds = Number($("#f-rounds")?.value || 0);
      config.max_attempts_per_target = Number($("#f-attempts")?.value || 2);
      config.min_tickets = Number($("#f-min-tickets")?.value || 1);
      config.refresh_on_target_failed = Boolean($("#f-refresh-fail")?.checked);
      config.preset_team = presetTeam;
      config.bonuses = collectCheckedValues("data-bonus");
    } else if (rawType === "soul_zone") {
      config.dungeon = $("#f-dungeon")?.value || "八岐大蛇";
      config.stage = ($("#f-stage")?.value || "悲鸣").trim();
      config.max_battles = Number($("#f-battles")?.value || 0);
      config.max_stamina_consume = maxStamina;
      config.preset_team = presetTeam;
      config.bonuses = collectCheckedValues("data-bonus");
      config.stop_on_storage_full = Boolean($("#f-stop-storage")?.checked);
    } else if (rawType === "awakening_zone") {
      config.dungeon = $("#f-dungeon")?.value || "火麒麟";
      config.stage = ($("#f-stage")?.value || "拾层").trim();
      config.max_battles = Number($("#f-battles")?.value || 0);
      config.max_stamina_consume = maxStamina;
      config.preset_team = presetTeam;
      config.bonuses = collectCheckedValues("data-bonus");
    } else if (rawType === "wanted_quests") {
      config.max_bounties = Number($("#f-bounties")?.value || 4);
      config.max_battles = Number($("#f-battles")?.value || 0);
      config.preset_team = presetTeam;
      config.skip_demon_seal = Boolean($("#f-skip-demon")?.checked);
      config.allow_challenge_ticket = Boolean($("#f-allow-ticket")?.checked);
    } else if (rawType === "secret_zone") {
      config.zone_name = ($("#f-zone-name")?.value || "").trim();
      config.stage = ($("#f-stage")?.value || "").trim();
      config.max_battles = Number($("#f-battles")?.value || 0);
      config.preset_team = presetTeam;
      config.stop_on_defeat = Boolean($("#f-stop-defeat")?.checked);
    } else if (rawType === "shikigami_challenge") {
      config.chapter_name = ($("#f-chapter-name")?.value || "").trim();
      config.shikigami_name = ($("#f-shiki-name")?.value || "").trim();
      config.max_battles = Number($("#f-battles")?.value || 1);
      config.preset_team = presetTeam;
    } else if (rawType === "equip_souls") {
      config.group_name = ($("#f-group")?.value || "").trim();
      config.team_name = ($("#f-team")?.value || "").trim();
    }
    return config;
  }

  function openTaskConfigModal(taskType, editIndex, config) {
    const item = TASK_BY_TYPE[taskType];
    if (!item) return;
    state.modalTaskType = taskType;
    state.modalEditIndex = editIndex;
    $("#cfg-modal-icon").innerHTML = ICONS[taskType] || ICONS.exploration;
    $("#cfg-modal-title").textContent = item.label;
    renderTaskForm(taskType, config);

    const isRunning = Boolean(state.snapshot?.is_running);
    const saveBtn = $("#btn-cfg-save");
    const addAnotherBtn = $("#btn-cfg-add-another");

    saveBtn.disabled = isRunning;
    addAnotherBtn.disabled = isRunning;

    if (editIndex !== null) {
      saveBtn.textContent = "保存修改";
      addAnotherBtn.classList.remove("hidden");
    } else {
      saveBtn.textContent = "保存并加入";
      addAnotherBtn.classList.add("hidden");
    }

    openModal("modal-task-config");
  }

  // ------------------------------------------------------------------
  // .oas 实时语法高亮引擎（与 TUI 一致）
  // ------------------------------------------------------------------
  const DSL_TASK_NAMES = new Set([
    "explore", "realm_raid", "soul_zone", "awakening_zone",
    "secret_zone", "shikigami_challenge", "wanted_quests", "equip_souls", "state",
  ]);
  const DSL_STATE_NAMES = new Set([
    "tickets", "ticket_cap", "tickets_full", "tickets_empty", "has_tickets",
    "challenge_tickets", "orochi_scales", "orochi_scales_cap", "golden_scales",
    "awakening_high", "awakening_mid", "awakening_low",
    "stamina", "stamina_spent", "has_stamina", "battles", "wins", "losses", "win_rate",
    "elapsed_seconds", "elapsed_minutes", "elapsed_hours",
    "wall_elapsed_seconds", "wall_elapsed_minutes", "wall_elapsed_hours",
    "excluded_seconds", "clock", "clock_hour", "clock_minute", "stamina_per_hour",
    "current_team", "current_group", "schedule_profile", "last_stop_reason",
    "rounds", "spent", "elapsed", "wall_elapsed",
    "storage_full", "battle_loss", "disconnect", "error", "stamina_low",
  ]);
  const DSL_ACTION_NAMES = new Set([
    "explore", "raid", "orochi", "soul", "souls", "yuhun", "equip", "use",
    "run", "run_when", "run_until", "run_while", "preset", "ensure",
    "farm_cycle", "refresh", "schedule", "set_schedule",
    "after", "before", "between", "wait", "sleep", "log",
    "return_courtyard", "shutdown", "shutdown_emulator",
  ]);
  const DSL_MODIFIERS = new Set([
    "hard", "normal", "solo", "leader", "member",
    "light", "medium", "heavy", "auto", "event", "manual",
    "team", "group", "exp", "drop", "gold", "boss", "all", "clear", "once", "fast",
  ]);
  const COND_KW = new Set(["if", "elif", "else", "when", "whenever", "on", "unless"]);
  const REPEAT_KW = new Set(["repeat", "while", "for", "until", "break", "continue", "stop"]);
  const DSL_KW = new Set([
    "params", "keep", "task", "finally", "try", "def", "return", "as", "pass", "with", "bonus", "from", "to",
  ]);
  const WORD_OPS = new Set(["and", "or", "not", "in", "is"]);

  const OAS_TOKEN_SRC =
    "(#[^\\n]*)|([fF]?(?:\"(?:\\\\.|[^\"\\\\])*\"|'(?:\\\\.|[^'\\\\])*'))|\\b(stop\\s+when|return\\s+courtyard|shutdown\\s+emulator|tickets\\s+full|tickets\\s+empty)\\b|\\b(\\d{1,2}:\\d{2})\\b|\\b(\\d+(?:\\.\\d+)?(?:ms|min|s|m|h|x))\\b|\\b(\\d+\\.\\d+|\\d+)\\b|(->|=>|===|!==|>=|<=|==|!=|:=|::|\\*\\*|//|\\+=|-=|\\*=|/=|%=|<<|>>|\\.\\.\\.|[+\\-*/%<>=])|\\b([A-Za-z_][A-Za-z0-9_]*)\\b";

  function getStringContext(lineBefore) {
    let inQuote = null;
    let isFstring = false;
    let braceDepth = 0;
    let esc = false;
    let i = 0;
    const n = lineBefore.length;
    while (i < n) {
      const ch = lineBefore[i];
      if (inQuote === null) {
        if (ch === "#") return "comment";
        if (ch === "'" || ch === '"') {
          const prev = i > 0 ? lineBefore[i - 1] : "";
          const prev2 = i > 1 ? lineBefore[i - 2] : "";
          isFstring = (prev === "f" || prev === "F") && !/[A-Za-z0-9_]/.test(prev2);
          inQuote = ch;
          braceDepth = 0;
          esc = false;
        }
        i += 1;
      } else {
        if (esc) {
          esc = false;
          i += 1;
          continue;
        }
        if (ch === "\\") {
          esc = true;
          i += 1;
          continue;
        }
        if (isFstring) {
          if (braceDepth === 0 && ch === "{" && lineBefore[i + 1] === "{") {
            i += 2;
            continue;
          }
          if (braceDepth === 0 && ch === "}" && lineBefore[i + 1] === "}") {
            i += 2;
            continue;
          }
          if (ch === "{") {
            braceDepth += 1;
            i += 1;
            continue;
          }
          if (ch === "}" && braceDepth > 0) {
            braceDepth -= 1;
            i += 1;
            continue;
          }
        }
        if (ch === inQuote && braceDepth === 0) {
          inQuote = null;
          isFstring = false;
        }
        i += 1;
      }
    }
    if (inQuote === null) return "code";
    return isFstring && braceDepth > 0 ? "fstring_expr" : "plain_string";
  }

  function emitSegmentWithDecor(text, startIdx, cls, cursorCol, lineDiags, lineMatches) {
    const endIdx = startIdx + text.length;
    const cuts = new Set([startIdx, endIdx]);
    if (cursorCol >= startIdx && cursorCol < endIdx) {
      cuts.add(cursorCol);
      cuts.add(cursorCol + 1);
    }
    if (lineDiags && lineDiags.length) {
      for (const d of lineDiags) {
        const ds = Math.max(startIdx, d.col);
        const de = Math.min(endIdx, Math.max(d.col + 1, d.end_col));
        if (ds < de) {
          cuts.add(ds);
          cuts.add(de);
        }
      }
    }
    if (lineMatches && lineMatches.length) {
      for (const sm of lineMatches) {
        const ms = Math.max(startIdx, sm.col);
        const me = Math.min(endIdx, sm.endCol);
        if (ms < me) {
          cuts.add(ms);
          cuts.add(me);
        }
      }
    }
    const pts = Array.from(cuts).sort((a, b) => a - b);
    let html = "";
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i];
      const b = pts[i + 1];
      if (a >= b) continue;
      const chunk = text.slice(a - startIdx, b - startIdx);
      const classes = [];
      if (cls) classes.push(cls);
      if (lineDiags && lineDiags.length) {
        let hasErr = false;
        let hasWarn = false;
        for (const d of lineDiags) {
          if (a >= d.col && b <= Math.max(d.col + 1, d.end_col)) {
            if (d.severity === "error") hasErr = true;
            else hasWarn = true;
          }
        }
        if (hasErr) classes.push("diag-err");
        else if (hasWarn) classes.push("diag-warn");
      }
      if (lineMatches && lineMatches.length) {
        let inMatch = false;
        let isCur = false;
        for (const sm of lineMatches) {
          if (a >= sm.col && b <= sm.endCol) {
            inMatch = true;
            if (sm.active) isCur = true;
          }
        }
        if (inMatch) classes.push("search-match");
        if (isCur) classes.push("search-match-cur");
      }
      if (cursorCol === a && b === a + 1) {
        classes.push("vim-block-caret");
      }
      const esc = escapeHtml(chunk);
      html += classes.length ? `<span class="${classes.join(" ")}">${esc}</span>` : esc;
    }
    return html;
  }

  function highlightFString(raw, baseOffset, cursorCol, lineDiags, lineMatches) {
    const quote = raw[1];
    const hasClosing = raw.length >= 3 && raw[raw.length - 1] === quote;
    const contentEnd = hasClosing ? raw.length - 1 : raw.length;
    let out = emitSegmentWithDecor(raw[0], baseOffset, "tok-fprefix", cursorCol, lineDiags, lineMatches);
    let litStart = 1;
    let i = 2;
    while (i < contentEnd) {
      const ch = raw[i];
      if (ch === "\\") {
        i += 2;
        continue;
      }
      if (ch === "{" && raw[i + 1] === "{") {
        i += 2;
        continue;
      }
      if (ch === "}" && raw[i + 1] === "}") {
        i += 2;
        continue;
      }
      if (ch === "{") {
        if (i > litStart) {
          out += emitSegmentWithDecor(raw.slice(litStart, i), baseOffset + litStart, "tok-string", cursorCol, lineDiags, lineMatches);
        }
        out += emitSegmentWithDecor("{", baseOffset + i, "tok-fbrace", cursorCol, lineDiags, lineMatches);
        let j = i + 1;
        let depth = 0;
        let innerQ = null;
        let innerEsc = false;
        let fmtIdx = -1;
        let closeIdx = -1;
        while (j < contentEnd) {
          const c = raw[j];
          if (innerQ) {
            if (innerEsc) { innerEsc = false; j += 1; continue; }
            if (c === "\\") { innerEsc = true; j += 1; continue; }
            if (c === innerQ) innerQ = null;
            j += 1;
            continue;
          }
          if (c === "'" || c === '"') {
            innerQ = c;
            j += 1;
            continue;
          }
          if (c === "(" || c === "[" || c === "{") {
            depth += 1;
          } else if (c === ")" || c === "]") {
            if (depth > 0) depth -= 1;
          } else if (c === "}") {
            if (depth === 0) {
              closeIdx = j;
              break;
            }
            depth -= 1;
          } else if (c === ":" && depth === 0 && fmtIdx === -1 && raw[j + 1] !== "=") {
            fmtIdx = j;
          }
          j += 1;
        }
        const exprEnd = closeIdx !== -1 ? closeIdx : contentEnd;
        if (fmtIdx !== -1 && fmtIdx < exprEnd) {
          const expr = raw.slice(i + 1, fmtIdx);
          if (expr) {
            out += highlightOasSegment(expr, baseOffset + i + 1, cursorCol, lineDiags, lineMatches);
          }
          out += emitSegmentWithDecor(raw.slice(fmtIdx, exprEnd), baseOffset + fmtIdx, "tok-modifier", cursorCol, lineDiags, lineMatches);
        } else {
          const expr = raw.slice(i + 1, exprEnd);
          if (expr) {
            out += highlightOasSegment(expr, baseOffset + i + 1, cursorCol, lineDiags, lineMatches);
          }
        }
        if (closeIdx !== -1) {
          out += emitSegmentWithDecor("}", baseOffset + closeIdx, "tok-fbrace", cursorCol, lineDiags, lineMatches);
          i = closeIdx + 1;
          litStart = i;
        } else {
          i = contentEnd;
          litStart = i;
        }
        continue;
      }
      i += 1;
    }
    if (litStart < raw.length) {
      out += emitSegmentWithDecor(raw.slice(litStart), baseOffset + litStart, "tok-string", cursorCol, lineDiags, lineMatches);
    }
    return out;
  }

  function highlightOasSegment(segment, baseOffset = 0, cursorCol = -1, lineDiags = null, lineMatches = null) {
    let out = "";
    let last = 0;
    const re = new RegExp(OAS_TOKEN_SRC, "g");
    let m;
    while ((m = re.exec(segment)) !== null) {
      if (m.index > last) {
        out += emitSegmentWithDecor(segment.slice(last, m.index), baseOffset + last, "", cursorCol, lineDiags, lineMatches);
      }
      const raw = m[0];
      const nextChar = segment[m.index + raw.length] || "";
      if (m[2] && (raw[0] === "f" || raw[0] === "F") && (raw[1] === "'" || raw[1] === '"')) {
        out += highlightFString(raw, baseOffset + m.index, cursorCol, lineDiags, lineMatches);
        last = m.index + raw.length;
        continue;
      }
      let cls = "";
      if (m[1]) cls = "tok-comment";
      else if (m[2]) cls = "tok-string";
      else if (m[3]) cls = m[3].startsWith("tickets") ? "tok-state" : "tok-keyword";
      else if (m[4] || m[5] || m[6]) cls = "tok-number";
      else if (m[7]) cls = "tok-op";
      else if (m[8]) {
        const id = m[8];
        if (id === "True" || id === "False" || id === "true" || id === "false" || id === "None") {
          cls = "tok-state";
        } else if (COND_KW.has(id)) cls = "tok-cond";
        else if (REPEAT_KW.has(id)) cls = "tok-repeat";
        else if (WORD_OPS.has(id) || DSL_KW.has(id)) cls = "tok-keyword";
        else if (DSL_TASK_NAMES.has(id) && nextChar === ".") cls = "tok-class";
        else if (DSL_ACTION_NAMES.has(id)) cls = "tok-action";
        else if (DSL_STATE_NAMES.has(id)) cls = "tok-state";
        else if (DSL_MODIFIERS.has(id)) cls = "tok-modifier";
        else if (nextChar === "(") cls = "tok-func";
      }
      out += emitSegmentWithDecor(raw, baseOffset + m.index, cls, cursorCol, lineDiags, lineMatches);
      last = m.index + raw.length;
    }
    if (last < segment.length) {
      out += emitSegmentWithDecor(segment.slice(last), baseOffset + last, "", cursorCol, lineDiags, lineMatches);
    }
    return out;
  }

  function highlightOasLine(line, cursorCol = -1, lineDiags = null, lineMatches = null) {
    let out = highlightOasSegment(line, 0, cursorCol, lineDiags, lineMatches);
    if (cursorCol === line.length) {
      out += '<span class="vim-block-caret">&nbsp;</span>';
    }
    return out;
  }

  function highlightOasCode(code, cursorRow = -1, cursorCol = -1, diagnostics = null, searchMatches = null, activeMatchIndex = -1) {
    const diagByLine = new Map();
    if (diagnostics && diagnostics.length) {
      for (const d of diagnostics) {
        const ln = Number(d.line) || 1;
        if (!diagByLine.has(ln)) diagByLine.set(ln, []);
        diagByLine.get(ln).push(d);
      }
    }
    const matchesByLine = new Map();
    if (searchMatches && searchMatches.length) {
      searchMatches.forEach((sm, idx) => {
        if (!matchesByLine.has(sm.row)) matchesByLine.set(sm.row, []);
        matchesByLine.get(sm.row).push({ col: sm.col, endCol: sm.endCol, active: idx === activeMatchIndex });
      });
    }
    return String(code)
      .split("\n")
      .map((line, idx) =>
        highlightOasLine(
          line,
          idx === cursorRow ? cursorCol : -1,
          diagByLine.get(idx + 1) || null,
          matchesByLine.get(idx) || null
        )
      )
      .join("\n");
  }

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
  // Mini-LSP 鼠标悬浮提示与诊断跳转
  // ------------------------------------------------------------------
  let _measureCanvasCtx = null;
  function measureTextWidth(text, font) {
    if (!_measureCanvasCtx) {
      const canvas = document.createElement("canvas");
      _measureCanvasCtx = canvas.getContext("2d");
    }
    _measureCanvasCtx.font = font;
    return _measureCanvasCtx.measureText(text).width;
  }

  function getRowColFromPointer(ta, clientX, clientY) {
    const rect = ta.getBoundingClientRect();
    const style = getComputedStyle(ta);
    const padTop = parseFloat(style.paddingTop) || 2;
    const padLeft = parseFloat(style.paddingLeft) || 6;
    const fontSize = parseFloat(style.fontSize) || 13;
    const computedLh = parseFloat(style.lineHeight);
    const lineHeight = Number.isFinite(computedLh) ? computedLh : fontSize * 1.42;
    const font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;

    const xInStage = clientX - rect.left;
    const yInStage = clientY - rect.top;
    const yContent = yInStage + ta.scrollTop - padTop;
    const xContent = xInStage + ta.scrollLeft - padLeft;
    if (yContent < 0 || xContent < 0) return null;

    const lines = ta.value.split("\n");
    const row = Math.floor(yContent / lineHeight);
    if (row < 0 || row >= lines.length) return null;

    const line = lines[row];
    if (!line) return null;
    const lineWidth = measureTextWidth(line, font);
    if (xContent > lineWidth + 10) return null;

    let col = 0;
    let acc = 0;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i] === "\t" ? "    " : line[i];
      const w = measureTextWidth(ch, font);
      if (xContent < acc + w) {
        col = i;
        break;
      }
      acc += w;
      col = i + 1;
    }
    if (col >= line.length) col = line.length - 1;
    return { row, col, xInStage, yInStage, lineHeight };
  }

  function lookupHoverAt(row, col) {
    const ta = $("#script-code-input");
    const lines = ta.value.split("\n");
    const line = lines[row] || "";
    const lineNo = row + 1;

    // 1. 诊断信息优先（命中下划线区间，或该行存在语法错误时整行命中）
    const lineDiags = state.diagnostics.filter((d) => Number(d.line) === lineNo);
    let matchedDiags = lineDiags.filter((d) => {
      const s = Number(d.col) || 0;
      const e = Math.max(s + 1, Number(d.end_col) || s + 1);
      return col >= s && col < e;
    });
    if (!matchedDiags.length && lineDiags.some((d) => d.severity === "error")) {
      matchedDiags = lineDiags.filter((d) => d.severity === "error");
    }

    // 2. .oas 语法 / 动作 / 状态变量悬浮文档（普通字符串与注释内不弹文档，f-string {} 内允许）
    let doc = null;
    const docsMap = state.meta.hover_docs || {};
    const strCtx = getStringContext(line.slice(0, col));
    const allowDoc = strCtx === "code" || strCtx === "fstring_expr";
    if (allowDoc && line[col] && !/\s/.test(line[col])) {
      // 先查多词短语
      const phrases = [
        "stop when",
        "return courtyard",
        "shutdown emulator",
        "tickets full",
        "tickets empty",
      ];
      for (const ph of phrases) {
        let idx = line.indexOf(ph);
        while (idx !== -1) {
          if (col >= idx && col < idx + ph.length && docsMap[ph]) {
            doc = docsMap[ph];
            break;
          }
          idx = line.indexOf(ph, idx + 1);
        }
        if (doc) break;
      }

      // 再查完整标识符或 obj.method
      if (!doc && /[A-Za-z0-9_.]/.test(line[col])) {
        let start = col;
        let end = col;
        while (start > 0 && /[A-Za-z0-9_.]/.test(line[start - 1])) start -= 1;
        while (end < line.length && /[A-Za-z0-9_.]/.test(line[end])) end += 1;
        const dotted = line.slice(start, end);
        if (docsMap[dotted]) {
          doc = docsMap[dotted];
        } else {
          let wStart = col;
          let wEnd = col;
          while (wStart > 0 && /[A-Za-z0-9_]/.test(line[wStart - 1])) wStart -= 1;
          while (wEnd < line.length && /[A-Za-z0-9_]/.test(line[wEnd])) wEnd += 1;
          const word = line.slice(wStart, wEnd);
          if (docsMap[word]) doc = docsMap[word];
        }
      }
    }

    if (!matchedDiags.length && !doc) return null;
    return { diags: matchedDiags, doc };
  }

  function hideHoverCard() {
    clearTimeout(state.hoverTimer);
    state.hoverKey = "";
    const card = $("#editor-hover-card");
    if (card) card.classList.add("hidden");
  }

  function makeHoverKey(row, info) {
    if (!info) return "";
    const diagKey = (info.diags || []).map((d) => `${d.severity}:${d.col}:${d.message}`).join("|");
    return `${row}:${info.doc?.title || ""}:${diagKey}`;
  }

  const HOVER_TYPE_NAMES = new Set([
    "int", "float", "str", "bool", "None", "list", "dict", "tuple",
    "Result", "Any", "Optional", "Literal", "Duration", "Stamina",
  ]);

  function highlightHoverSignature(sig) {
    const re =
      /([fF]?(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'))|(<[^>\n]+>)|\b(stop\s+when|return\s+courtyard|shutdown\s+emulator|tickets\s+full|tickets\s+empty)\b|\b(\d{1,2}:\d{2}|\d+(?:\.\d+)?(?:ms|min|s|m|h|x)|\d+\.\d+|\d+)\b|(->|>=|<=|==|!=|\||[+\-*/%<>=])|([\[\](){},:])|\b([A-Za-z_][A-Za-z0-9_]*)\b/g;
    let out = "";
    let last = 0;
    let m;
    while ((m = re.exec(sig)) !== null) {
      if (m.index > last) {
        out += escapeHtml(sig.slice(last, m.index));
      }
      const raw = m[0];
      const after = sig.slice(m.index + raw.length);
      if (m[1] && (raw[0] === "f" || raw[0] === "F") && (raw[1] === "'" || raw[1] === '"')) {
        out += highlightFString(raw, 0, -1, null, null);
      } else if (m[1]) {
        out += `<span class="tok-string">${escapeHtml(raw)}</span>`;
      } else if (m[2]) {
        out += `<span class="tok-placeholder">${escapeHtml(raw)}</span>`;
      } else if (m[3]) {
        const cls = m[3].startsWith("tickets") ? "tok-state" : "tok-keyword";
        out += `<span class="${cls}">${escapeHtml(raw)}</span>`;
      } else if (m[4]) {
        out += `<span class="tok-number">${escapeHtml(raw)}</span>`;
      } else if (m[5]) {
        out += `<span class="tok-op">${escapeHtml(raw)}</span>`;
      } else if (m[6]) {
        out += `<span class="tok-punct">${escapeHtml(raw)}</span>`;
      } else if (m[7]) {
        const id = m[7];
        const nextChar = after[0] || "";
        const isParamName = /^\s*=[^=]/.test(after);
        let cls = "";
        if (id === "True" || id === "False" || id === "true" || id === "false") cls = "tok-number";
        else if (HOVER_TYPE_NAMES.has(id)) cls = "tok-class";
        else if (isParamName) cls = "tok-param";
        else if (COND_KW.has(id)) cls = "tok-cond";
        else if (REPEAT_KW.has(id)) cls = "tok-repeat";
        else if (WORD_OPS.has(id) || DSL_KW.has(id)) cls = "tok-keyword";
        else if (DSL_TASK_NAMES.has(id) && nextChar === ".") cls = "tok-class";
        else if (DSL_ACTION_NAMES.has(id)) cls = "tok-action";
        else if (DSL_STATE_NAMES.has(id)) cls = "tok-state";
        else if (DSL_MODIFIERS.has(id)) cls = "tok-modifier";
        else if (nextChar === "(") cls = "tok-func";
        else if (/^[A-Z]/.test(id)) cls = "tok-class";
        out += cls ? `<span class="${cls}">${escapeHtml(raw)}</span>` : escapeHtml(raw);
      } else {
        out += escapeHtml(raw);
      }
      last = m.index + raw.length;
    }
    if (last < sig.length) out += escapeHtml(sig.slice(last));
    return out;
  }

  function formatHoverSignatureLines(sig, kind) {
    const trimmed = String(sig || "").trim();
    if (!trimmed) return "";

    // 函数签名多参数自动分行（类似 Neovim pyright）
    const fnMatch = trimmed.match(/^([A-Za-z_][A-Za-z0-9_.]*)\((.+)\)(\s*->\s*.+)?$/);
    if (fnMatch && trimmed.length > 44) {
      const args = [];
      let cur = "";
      let depth = 0;
      let q = null;
      for (let i = 0; i < fnMatch[2].length; i++) {
        const c = fnMatch[2][i];
        if (q) {
          cur += c;
          if (c === q && fnMatch[2][i - 1] !== "\\") q = null;
        } else if (c === "'" || c === '"') {
          q = c;
          cur += c;
        } else if (c === "(" || c === "[" || c === "{") {
          depth += 1;
          cur += c;
        } else if (c === ")" || c === "]" || c === "}") {
          depth -= 1;
          cur += c;
        } else if (c === "," && depth === 0) {
          if (cur.trim()) args.push(cur.trim());
          cur = "";
        } else {
          cur += c;
        }
      }
      if (cur.trim()) args.push(cur.trim());
      if (args.length >= 2) {
        const ret = fnMatch[3] ? fnMatch[3].trim() : "";
        return `${fnMatch[1]}(\n${args.map((a) => `    ${a},`).join("\n")}\n)${ret ? ` ${ret}` : ""}`;
      }
    }

    // 高层 DSL 长语法模板（如 explore [hard|normal] [with ...] ...）按可选子句优雅换行
    if (kind === "syntax" && trimmed.length > 46 && /^[^\s[]+\s+\[/.test(trimmed)) {
      const parts = [];
      let headEnd = trimmed.indexOf("[");
      const head = trimmed.slice(0, headEnd).trim();
      let i = headEnd;
      while (i < trimmed.length) {
        while (i < trimmed.length && /\s/.test(trimmed[i])) i++;
        if (i >= trimmed.length) break;
        if (trimmed[i] === "[") {
          let depth = 0;
          let j = i;
          while (j < trimmed.length) {
            if (trimmed[j] === "[") depth++;
            else if (trimmed[j] === "]") {
              depth--;
              if (depth === 0) { j++; break; }
            }
            j++;
          }
          parts.push(trimmed.slice(i, j));
          i = j;
        } else {
          parts.push(trimmed.slice(i).trim());
          break;
        }
      }
      if (parts.length >= 2) {
        return `${head}\n${parts.map((p) => `    ${p}`).join("\n")}`;
      }
    }
    return trimmed;
  }

  function parseHoverDoc(doc) {
    const kind = doc.kind || "doc";
    const title = doc.title || "";
    const rawDetail = String(doc.detail || "").trim();
    const kindMap = {
      fn: "function",
      param: "parameter",
      state: "state",
      syntax: "syntax",
      keyword: "keyword",
      modifier: "modifier",
    };
    const kindLabel = kindMap[kind] || kind;

    let signature = "";
    let example = "";
    let description = "";

    if (rawDetail.includes(" — ")) {
      const idx = rawDetail.indexOf(" — ");
      let left = rawDetail.slice(0, idx).trim();
      description = rawDetail.slice(idx + 3).trim();
      if (kind === "state") {
        const sm = left.match(/^([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]+)\)$/);
        if (sm) left = `${sm[1]}: ${sm[2]}`;
      }
      signature = left;
    } else if (/\s+例:\s*/.test(rawDetail)) {
      const [left, right] = rawDetail.split(/\s+例:\s*/);
      signature = left.trim();
      const noteMatch = right.match(/^(.+?)\s*（([^）]+)）\s*$/);
      if (noteMatch) {
        example = noteMatch[1].trim();
        description = noteMatch[2].trim();
      } else {
        example = right.trim();
      }
    } else if (/\s{2,}/.test(rawDetail)) {
      const idx = rawDetail.search(/\s{2,}/);
      signature = rawDetail.slice(0, idx).trim();
      description = rawDetail.slice(idx).trim();
    } else if (kind === "syntax" && title && rawDetail.startsWith(`${title}: `)) {
      signature = `${title}:`;
      description = rawDetail.slice(title.length + 2).trim();
    } else if (kind === "syntax" || kind === "fn" || kind === "param") {
      signature = rawDetail || title;
    } else {
      signature = title;
      description = rawDetail;
    }

    return {
      kindLabel,
      signature: formatHoverSignatureLines(signature, kind),
      example,
      description,
    };
  }

  function formatHoverRichText(text) {
    return String(text || "")
      .split(/(`[^`]+`|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")/g)
      .map((part, idx) => {
        if (idx % 2 === 1) {
          if (part.startsWith("`") && part.endsWith("`")) {
            return `<code class="hover-inline-code">${highlightHoverSignature(part.slice(1, -1))}</code>`;
          }
          return `<span class="tok-string">${escapeHtml(part)}</span>`;
        }
        return escapeHtml(part);
      })
      .join("");
  }

  function showHoverCard(info, xInStage, yInStage, lineHeight, hoverKey = "") {
    const card = $("#editor-hover-card");
    const stage = card?.parentElement;
    if (!card || !stage) return;
    state.hoverKey = hoverKey;

    const sections = [];

    if (info.diags && info.diags.length) {
      const diagHtml = info.diags
        .map((d) => {
          const isErr = d.severity === "error";
          return `
            <div class="hover-meta-head">
              <span class="hover-source ${isErr ? "err" : "warn"}">${isErr ? "✕" : "▲"} ${isErr ? "error" : "warning"}</span>
              <span class="muted">oas-lint</span>
            </div>
            <div class="hover-diag-msg">${formatHoverRichText(d.message)}</div>
          `;
        })
        .join("");
      sections.push(`<div class="hover-section">${diagHtml}</div>`);
    }

    if (info.doc) {
      const parsed = parseHoverDoc(info.doc);
      let docBody = `
        <div class="hover-meta-head">
          <span class="hover-source">ⓘ oas-lsp</span>
        </div>
        <div class="hover-lang">◈ oas</div>
      `;
      if (parsed.signature) {
        const prefix = `<span class="hover-kind-tag">(${escapeHtml(parsed.kindLabel)})</span> `;
        docBody += `<pre class="hover-code">${prefix}${highlightHoverSignature(parsed.signature)}</pre>`;
      }
      sections.push(`<div class="hover-section">${docBody}</div>`);

      if (parsed.example || parsed.description) {
        let extra = "";
        if (parsed.example) {
          extra += `<div class="hover-example-label">示例</div><pre class="hover-code">${highlightOasCode(parsed.example)}</pre>`;
        }
        if (parsed.description) {
          extra += `<div class="hover-desc">${formatHoverRichText(parsed.description)}</div>`;
        }
        sections.push(`<div class="hover-section">${extra}</div>`);
      }
    }

    card.innerHTML = sections.join("");
    card.classList.remove("hidden");

    const stageW = stage.clientWidth;
    const stageH = stage.clientHeight;
    const cardW = card.offsetWidth;
    const cardH = card.offsetHeight;

    let left = Math.max(8, Math.min(xInStage, stageW - cardW - 10));
    let top = yInStage + lineHeight + 2;
    if (top + cardH > stageH - 8) {
      const above = yInStage - cardH - 4;
      if (above >= 8) top = above;
      else top = Math.max(8, stageH - cardH - 8);
    }
    card.style.left = `${left}px`;
    card.style.top = `${Math.max(8, top)}px`;
  }

  function showHoverAtCursor() {
    const card = $("#editor-hover-card");
    if (card && !card.classList.contains("hidden")) {
      hideHoverCard();
      return;
    }
    const ta = $("#script-code-input");
    if (!ta) return;
    ensureCursorVisible(ta);
    syncCodeScroll();
    const { row, col } = getCursorRowCol(ta);
    const info = lookupHoverAt(row, col);
    if (!info) {
      hideHoverCard();
      return;
    }
    const style = getComputedStyle(ta);
    const padTop = parseFloat(style.paddingTop) || 2;
    const padLeft = parseFloat(style.paddingLeft) || 6;
    const fontSize = parseFloat(style.fontSize) || 13;
    const computedLh = parseFloat(style.lineHeight);
    const lineHeight = Number.isFinite(computedLh) ? computedLh : fontSize * 1.42;
    const font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    const lines = ta.value.split("\n");
    const line = lines[row] || "";
    const prefix = line.slice(0, col).replace(/\t/g, "    ");
    const xInStage = padLeft + measureTextWidth(prefix, font) - ta.scrollLeft;
    const yInStage = padTop + row * lineHeight - ta.scrollTop;
    showHoverCard(info, xInStage, yInStage, lineHeight, makeHoverKey(row, info));
  }

  function jumpToFirstDiagnostic() {
    if (!state.diagnostics.length) return;
    const first = state.diagnostics.find((d) => d.severity === "error") || state.diagnostics[0];
    const ta = $("#script-code-input");
    if (!ta || !first) return;
    const lines = ta.value.split("\n");
    const targetRow = Math.max(0, Math.min(lines.length - 1, (Number(first.line) || 1) - 1));
    const targetCol = Math.max(0, Math.min(lines[targetRow].length, Number(first.col) || 0));
    let pos = 0;
    for (let i = 0; i < targetRow; i++) pos += lines[i].length + 1;
    pos += targetCol;
    ta.focus();
    ta.setSelectionRange(pos, pos);
    const computedLh = parseFloat(getComputedStyle(ta).lineHeight);
    const lh = Number.isFinite(computedLh) ? computedLh : 21.45;
    ta.scrollTop = Math.max(0, targetRow * lh - ta.clientHeight / 3);
    syncCodeEditorVisuals();
  }

  // ------------------------------------------------------------------
  // 智能补全与实时校验
  // ------------------------------------------------------------------
  function hideCompletions() {
    state.completions.open = false;
    state.completions.items = [];
    $("#completion-popup").classList.add("hidden");
  }

  function renderCompletionPopup() {
    const popup = $("#completion-popup");
    const { items, activeIndex } = state.completions;
    if (!items.length) {
      hideCompletions();
      return;
    }
    popup.innerHTML = "";
    items.forEach((item, idx) => {
      const div = document.createElement("div");
      div.className = `comp-item${idx === activeIndex ? " active" : ""}`;
      div.setAttribute("role", "option");
      const kind = document.createElement("span");
      kind.className = `comp-kind kind-${item.kind || "var"}`;
      kind.textContent = item.kind || "var";
      const label = document.createElement("span");
      label.className = "comp-label";
      label.textContent = item.label || item.insert_text || "";
      const doc = document.createElement("span");
      doc.className = "comp-doc";
      doc.textContent = [item.detail, item.doc].filter(Boolean).join(" — ");
      div.append(kind, label, doc);
      div.addEventListener("mousedown", (ev) => {
        ev.preventDefault();
        acceptCompletion(idx);
      });
      popup.append(div);
    });

    const ta = $("#script-code-input");
    const { row } = getCursorRowCol(ta);
    const style = getComputedStyle(ta);
    const padTop = parseFloat(style.paddingTop) || 6;
    const computedLh = parseFloat(style.lineHeight);
    const lineHeight = Number.isFinite(computedLh) ? computedLh : 21.45;
    const rawTop = padTop + (row + 1) * lineHeight - ta.scrollTop + 4;
    const maxTop = Math.max(12, ta.clientHeight - 180);
    popup.style.top = `${Math.max(12, Math.min(rawTop, maxTop))}px`;
    popup.classList.remove("hidden");

    const activeEl = popup.children[activeIndex];
    if (activeEl) activeEl.scrollIntoView({ block: "nearest" });
  }

  function acceptCompletion(idx = state.completions.activeIndex) {
    const item = state.completions.items[idx];
    if (!item) return;
    const ta = $("#script-code-input");
    const { row, col } = getCursorRowCol(ta);
    const lines = ta.value.split("\n");
    const line = lines[row] || "";
    const startCol = Math.min(state.completions.startCol, col);
    const insertText = item.insert_text || item.label || "";
    lines[row] = line.slice(0, startCol) + insertText + line.slice(col);
    ta.value = lines.join("\n");

    let newPos = 0;
    for (let i = 0; i < row; i++) newPos += lines[i].length + 1;
    newPos += startCol + insertText.length;
    ta.focus();
    ta.setSelectionRange(newPos, newPos);

    hideCompletions();
    syncCodeEditorVisuals({ scrollIntoView: true });
    scheduleLiveValidate(false);
  }

  function requestCompletions(explicit = false, hintOnly = false) {
    if (hintOnly) return;
    clearTimeout(state.completeTimer);
    const ta = $("#script-code-input");
    const run = async () => {
      const { row, col } = getCursorRowCol(ta);
      const lines = ta.value.split("\n");
      const lineBefore = (lines[row] || "").slice(0, col);
      const strCtx = getStringContext(lineBefore);
      if (strCtx === "comment") {
        hideCompletions();
        return;
      }
      if (strCtx === "plain_string" && !/\b[A-Za-z_][A-Za-z0-9_]*\s*=\s*['"][^'"]*$/.test(lineBefore)) {
        hideCompletions();
        return;
      }
      const seq = ++state.completeSeq;
      try {
        const res = await apiFetch("/api/scripts/complete", {
          method: "POST",
          body: JSON.stringify({ code: ta.value, row, col, explicit }),
        });
        if (seq !== state.completeSeq) return;
        const items = res.items || [];
        if (!items.length) {
          hideCompletions();
          return;
        }
        state.completions = {
          open: true,
          items,
          startCol: res.start_col ?? col,
          activeIndex: 0,
        };
        renderCompletionPopup();
      } catch {}
    };
    if (explicit) run();
    else state.completeTimer = setTimeout(run, 90);
  }

  function setHint(text, kind) {
    const bar = $("#script-hint-bar");
    const diag = $("#script-hint-text");
    if (diag) {
      diag.textContent = text;
      diag.title = state.diagnostics.length ? "点击跳转到首个诊断" : text;
    }
    if (bar) bar.className = `editor-statusline${kind ? " " + kind : ""}`;
  }

  function scheduleLiveValidate(immediate = false) {
    clearTimeout(state.validateTimer);
    const code = $("#script-code-input").value;
    if (!code.trim()) {
      state.validateSeq += 1;
      state.diagnostics = [];
      syncCodeEditorVisuals();
      setHint("—", "");
      return;
    }
    const run = async () => {
      const seq = ++state.validateSeq;
      try {
        const res = await apiFetch("/api/scripts/validate", {
          method: "POST",
          body: JSON.stringify({ code }),
        });
        if (seq !== state.validateSeq) return;
        state.diagnostics = Array.isArray(res.diagnostics) ? res.diagnostics : [];
        syncCodeEditorVisuals();

        const errCount = state.diagnostics.filter((d) => d.severity === "error").length;
        const warnCount = state.diagnostics.filter((d) => d.severity === "warning").length;
        if (!res.ok || errCount > 0) {
          const n = Math.max(1, errCount);
          const warnPart = warnCount ? ` · ⚠ ${warnCount}` : "";
          setHint(`✗ ${n} ${n === 1 ? "error" : "errors"}${warnPart}`, "err");
        } else if (warnCount > 0) {
          setHint(`⚠ ${warnCount} ${warnCount === 1 ? "warning" : "warnings"}`, "warn");
        } else {
          setHint("✓ 0 errors", "ok");
        }
      } catch {}
    };
    if (immediate) run();
    else state.validateTimer = setTimeout(run, 260);
  }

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
  // 手机远程遥控配对弹窗
  // ------------------------------------------------------------------
  let tunnelPollTimer = null;

  function stopTunnelPoll() {
    if (tunnelPollTimer) {
      clearTimeout(tunnelPollTimer);
      tunnelPollTimer = null;
    }
  }

  function scheduleTunnelPoll() {
    stopTunnelPoll();
    const modal = $("#modal-remote");
    if (!modal || modal.classList.contains("hidden")) return;
    tunnelPollTimer = setTimeout(async () => {
      if (!modal || modal.classList.contains("hidden")) return;
      try {
        const nextInfo = await apiFetch("/api/pairing");
        renderRemoteModalContent(nextInfo);
      } catch {}
    }, 900);
  }

  function renderRemoteModalContent(info) {
    const body = $("#remote-pairing-body");
    const tunnel = info.tunnel || {};
    const tStatus = tunnel.status || "stopped";
    const tRunning = Boolean(tunnel.running);
    const tStarting = tStatus === "starting";

    if (tStarting) scheduleTunnelPoll();
    else stopTunnelPoll();

    let tunnelBadgeText = "未开启";
    let tunnelBadgeClass = "";
    let tunnelSub = "";
    let tunnelBtnHtml = `<button id="btn-tunnel-start" class="primary-pill sm">开启公网隧道</button>`;

    if (tRunning) {
      tunnelBadgeText = "已就绪";
      tunnelBadgeClass = "ok";
      tunnelBtnHtml = `<button id="btn-tunnel-stop" class="glass-btn sm danger">关闭公网隧道</button>`;
    } else if (tStarting) {
      tunnelBadgeText = "连接中...";
      tunnelBadgeClass = "warn";
      tunnelSub = "正在建立公网隧道...";
      tunnelBtnHtml = `<button id="btn-tunnel-stop" class="glass-btn sm danger">取消</button>`;
    } else if (tStatus === "error") {
      tunnelBadgeText = "连接失败";
      tunnelBadgeClass = "err";
      tunnelSub = tunnel.error || "连接失败，请检查网络或 cloudflared。";
      tunnelBtnHtml = `<button id="btn-tunnel-start" class="primary-pill sm">重试开启</button>`;
    } else if (tunnel.installed === false) {
      tunnelBadgeText = "未安装";
      tunnelBadgeClass = "warn";
      tunnelSub = "未检测到 cloudflared，请先安装后重试。";
      tunnelBtnHtml = `<button id="btn-tunnel-start" class="glass-btn sm">重新检测</button>`;
    }

    const endpoints =
      info.remote_endpoints && info.remote_endpoints.length
        ? info.remote_endpoints
        : (info.remote_urls || []).map((url) => ({ kind: "lan", label: "局域网", url }));

    const listHtml = endpoints.length
      ? endpoints
          .map(
            (ep) => `
          <div class="pairing-box">
            <div class="pairing-item">
              <span class="pairing-badge kind-${escapeHtml(ep.kind || "other")}">${escapeHtml(ep.label || "网络")}</span>
              <span class="pairing-url mono">${escapeHtml(ep.url)}</span>
            </div>
            <button class="glass-btn sm" data-copy-text="${escapeHtml(ep.url)}">复制</button>
          </div>
        `
          )
          .join("")
      : tStarting
      ? '<p class="muted sm-text">等待分配公网链接...</p>'
      : "";

    const subHtml = tunnelSub ? `<p class="muted sm-text">${escapeHtml(tunnelSub)}</p>` : "";

    body.innerHTML = `
      <div class="tunnel-status-card">
        <div class="tunnel-status-head">
          <div class="tunnel-status-title">
            <strong>Cloudflare 公网隧道</strong>
            <span class="tunnel-pill ${tunnelBadgeClass}">${tunnelBadgeText}</span>
          </div>
          ${tunnelBtnHtml}
        </div>
        ${subHtml}
      </div>
      ${listHtml}
      <div class="pairing-token-row">
        <span class="muted">固定令牌：<code class="mono">${escapeHtml(info.token)}</code></span>
        <button id="btn-reset-token" class="glass-btn sm danger">重置令牌</button>
      </div>
    `;

    body.querySelectorAll("[data-copy-text]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(btn.getAttribute("data-copy-text") || "");
          showToast("配对链接已复制");
        } catch {
          showToast("请长按链接手动复制");
        }
      });
    });

    $("#btn-tunnel-start")?.addEventListener("click", async () => {
      const btn = $("#btn-tunnel-start");
      if (btn) btn.disabled = true;
      try {
        const nextInfo = await apiFetch("/api/tunnel/start", {
          method: "POST",
          body: JSON.stringify({ wait_seconds: 0.5 }),
        });
        renderRemoteModalContent(nextInfo);
      } catch (err) {
        if (btn) btn.disabled = false;
        showToast(err.message);
      }
    });

    $("#btn-tunnel-stop")?.addEventListener("click", async () => {
      const btn = $("#btn-tunnel-stop");
      if (btn) btn.disabled = true;
      stopTunnelPoll();
      try {
        const nextInfo = await apiFetch("/api/tunnel/stop", { method: "POST" });
        renderRemoteModalContent(nextInfo);
        showToast("已关闭 Cloudflare 公网隧道");
      } catch (err) {
        if (btn) btn.disabled = false;
        showToast(err.message);
      }
    });

    $("#btn-reset-token")?.addEventListener("click", async () => {
      const btn = $("#btn-reset-token");
      if (btn) btn.disabled = true;
      try {
        const nextInfo = await apiFetch("/api/pairing/reset", { method: "POST" });
        if (state.token && nextInfo.token) {
          state.token = nextInfo.token;
          localStorage.setItem(TOKEN_KEY, nextInfo.token);
          connectSSE();
        }
        renderRemoteModalContent(nextInfo);
        showToast("配对令牌已重置");
      } catch (err) {
        if (btn) btn.disabled = false;
        showToast(err.message);
      }
    });
  }

  async function openRemoteModal() {
    openModal("modal-remote");
    const body = $("#remote-pairing-body");
    body.innerHTML = '<p class="muted">正在读取远程隧道与网络状态...</p>';
    try {
      const info = await apiFetch("/api/pairing");
      renderRemoteModalContent(info);
    } catch (err) {
      body.innerHTML = `<p class="muted">${escapeHtml(err.message)}</p>`;
    }
  }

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

    // 自然语言任务编辑（点击保存一键检查并保存 + Vim 风格横条悬浮询问窗）
    const nlState = {
      answers: {},
      dismissed: new Set(),
      result: null,
      analyzed: false,
      pendingAction: null, // null | "save" | "queue"
      nameTouched: false,
      seq: 0,
      prevView: "overview",
    };

    const nlInput = $("#nl-input");
    const nlNameInput = $("#nl-name-input");
    const nlFloatOverlay = $("#nl-float-overlay");
    const nlVimFloat = $("#nl-vim-float");
    const nlSummaryStrip = $("#nl-summary-strip");
    const nlSummaryList = $("#nl-summary-list");
    const nlStatusText = $("#nl-status-text");
    const nlStatusDot = $("#nl-status-dot");
    const nlFloatCounter = $("#nl-float-counter");
    const btnNlBack = $("#btn-nl-back");
    const btnNlSaveOnly = $("#btn-nl-save-only");
    const btnNlSaveQueue = $("#btn-nl-save-queue");

    const isNlFloatOpen = () => Boolean(nlFloatOverlay && !nlFloatOverlay.classList.contains("hidden"));

    const getPendingNlQuestions = (res) => {
      const all = Array.isArray(res?.questions) ? res.questions : [];
      const pending = all.filter(
        (q) => !nlState.dismissed.has(q.id) && !(q.id in nlState.answers)
      );
      pending.sort((a, b) => {
        const ar = a.severity === "required" ? 0 : 1;
        const br = b.severity === "required" ? 0 : 1;
        return ar - br;
      });
      return pending;
    };

    const getActiveNlQuestion = (res) => {
      const pending = getPendingNlQuestions(res);
      return pending.length ? pending[0] : null;
    };

    const getSingleSuggestion = (q) => {
      if (!q) return null;
      if (q.suggestion && q.suggestion.value !== undefined) return q.suggestion;
      if (Array.isArray(q.options) && q.options.length) return q.options[0];
      return null;
    };

    const persistNlPlan = async (res, addToQueue) => {
      if (!res?.ready || !res?.code) return;
      let name = (nlNameInput?.value || "").trim() || res.suggested_name || "自然语言任务";
      if (!nlState.nameTouched) {
        const existing = new Set(state.scripts.map((s) => s.name));
        if (existing.has(name)) {
          let n = 2;
          while (existing.has(`${name}_${n}`)) n += 1;
          name = `${name}_${n}`;
        }
      }
      try {
        await apiFetch(`/api/scripts/${encodeURIComponent(name)}`, {
          method: "PUT",
          body: JSON.stringify({ code: res.code }),
        });
        await loadScripts();
        nlState.pendingAction = null;
        if (addToQueue && !state.snapshot?.is_running) {
          await addTaskToQueue("custom_script", { name });
          closeNlView();
          showToast(`已保存「${name}」并加入队列`);
        } else {
          closeNlView();
          showToast(`已保存「${name}」`);
        }
      } catch (err) {
        nlState.pendingAction = null;
        showToast(err.message);
      }
    };

    const renderNlFloat = (res, shouldOpen = false) => {
      if (!nlFloatOverlay || !nlVimFloat) return;
      const allQuestions = Array.isArray(res?.questions) ? res.questions : [];
      const pending = getPendingNlQuestions(res);
      const totalUnanswered = allQuestions.filter((q) => !(q.id in nlState.answers)).length;

      if (nlFloatCounter) {
        if (nlState.analyzed && totalUnanswered > 0) {
          nlFloatCounter.textContent = pending.length
            ? `${pending.length} 项待确认`
            : `${totalUnanswered} 项已跳过`;
          nlFloatCounter.classList.remove("hidden");
        } else {
          nlFloatCounter.classList.add("hidden");
        }
      }

      if (!shouldOpen || !pending.length) {
        nlFloatOverlay.classList.add("hidden");
        nlVimFloat.innerHTML = "";
        return;
      }

      const q = pending[0];
      const sug = getSingleSuggestion(q);
      const totalSteps = Math.max(allQuestions.length, pending.length);
      const currentStep = Math.min(totalSteps, totalSteps - pending.length + 1);
      const stepSuffix = totalSteps > 1 ? ` (${currentStep}/${totalSteps})` : "";

      nlVimFloat.innerHTML = `
        <div class="nl-float-bar-main">
          <div class="nl-float-body">
            <div class="nl-float-title">${escapeHtml(q.title || "请确认")}${stepSuffix}</div>
          </div>
          <div class="nl-float-actions">
            <button type="button" class="nl-float-btn primary" data-nl-act="accept" title="Enter">Yes</button>
            <button type="button" class="nl-float-btn" data-nl-act="dismiss" title="Esc">No</button>
            <button type="button" class="nl-float-custom-link" data-nl-act="toggle-custom">补充</button>
          </div>
        </div>
        <div class="nl-float-custom-box hidden" data-nl-custom-box>
          <input type="text" class="nl-float-custom-input" data-nl-custom-input placeholder="输入补充说明，按 Enter 确认" />
          <button type="button" class="nl-float-custom-submit" data-nl-act="submit-custom">确认</button>
        </div>
      `;

      nlFloatOverlay.classList.remove("hidden");

      const customBox = nlVimFloat.querySelector("[data-nl-custom-box]");
      const customInput = nlVimFloat.querySelector("[data-nl-custom-input]");

      nlVimFloat.querySelector('[data-nl-act="accept"]')?.addEventListener("click", () => {
        acceptActiveNlSuggestion();
      });
      nlVimFloat.querySelector('[data-nl-act="dismiss"]')?.addEventListener("click", () => {
        dismissActiveNlQuestion();
      });
      nlVimFloat.querySelector('[data-nl-act="toggle-custom"]')?.addEventListener("click", () => {
        customBox?.classList.toggle("hidden");
        if (customBox && !customBox.classList.contains("hidden")) {
          customInput?.focus();
        }
      });
      nlVimFloat.querySelector('[data-nl-act="submit-custom"]')?.addEventListener("click", () => {
        submitNlSupplement(customInput?.value || "");
      });
      customInput?.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          ev.stopPropagation();
          submitNlSupplement(customInput.value);
        } else if (ev.key === "Escape") {
          ev.preventDefault();
          ev.stopPropagation();
          customBox?.classList.add("hidden");
        }
      });
    };

    const renderNlResult = (res, openFloat = false) => {
      nlState.result = res;
      const isRunning = Boolean(state.snapshot?.is_running);
      if (btnNlSaveQueue) {
        btnNlSaveQueue.disabled = isRunning;
        btnNlSaveQueue.title = isRunning ? "运行中暂不可加入队列" : "";
      }

      if (!nlInput?.value.trim() || !nlState.analyzed) {
        nlSummaryStrip?.classList.add("hidden");
        nlFloatOverlay?.classList.add("hidden");
        nlFloatCounter?.classList.add("hidden");
        if (nlStatusDot) nlStatusDot.className = "nl-status-dot";
        if (nlStatusText) {
          nlStatusText.textContent = nlInput?.value.trim()
            ? "点击右上角「保存」检查并保存"
            : "输入任务内容后，点击右上角「保存」";
        }
        return;
      }

      const summary = Array.isArray(res?.summary) ? res.summary : [];
      if (summary.length && nlSummaryStrip && nlSummaryList) {
        nlSummaryList.innerHTML = summary
          .map(
            (item) => `
              <span class="nl-summary-item">
                <span class="nl-summary-label">${escapeHtml(item.label || "")}</span>
                <span class="nl-summary-val">${escapeHtml(item.value || "")}</span>
              </span>
            `
          )
          .join("");
        nlSummaryStrip.classList.remove("hidden");
      } else {
        nlSummaryStrip?.classList.add("hidden");
      }

      renderNlFloat(res, openFloat);

      if (nlStatusText) {
        if (!res?.ok || res?.validation_error) {
          if (nlStatusDot) nlStatusDot.className = "nl-status-dot warn";
          nlStatusText.textContent = res?.validation_error
            ? `${res.validation_error}，请写明具体副本或动作`
            : "未识别到可执行任务，请写明具体副本或动作";
        } else if (!res?.ready) {
          if (nlStatusDot) nlStatusDot.className = "nl-status-dot warn";
          nlStatusText.textContent = "尚有必需项未确认，点击右侧按钮继续";
        } else {
          if (nlStatusDot) nlStatusDot.className = "nl-status-dot ready";
          nlStatusText.textContent = "检查通过";
        }
      }

      if (!nlState.nameTouched && nlNameInput && res?.suggested_name) {
        nlNameInput.value = res.suggested_name;
      }
    };

    const runNlCheckAndMaybeSave = async ({ openFloat = true } = {}) => {
      const text = (nlInput?.value || "").trim();
      if (!text) {
        nlState.analyzed = false;
        nlState.pendingAction = null;
        renderNlResult(null, false);
        showToast("请先输入任务指令");
        nlInput?.focus();
        return;
      }
      const seq = ++nlState.seq;
      if (nlStatusText) nlStatusText.textContent = "检查中...";
      try {
        const res = await apiFetch("/api/scripts/translate", {
          method: "POST",
          body: JSON.stringify({
            text,
            answers: nlState.answers,
            output_style: "en",
          }),
        });
        if (seq !== nlState.seq) return;
        nlState.analyzed = true;
        if (!res?.ok) {
          nlState.pendingAction = null;
          if (res?.validation_error) showToast(res.validation_error);
          renderNlResult(res, false);
          return;
        }
        const pending = getPendingNlQuestions(res);
        if (pending.length) {
          renderNlResult(res, openFloat);
          return;
        }
        renderNlResult(res, false);
        if (res.ready && nlState.pendingAction) {
          await persistNlPlan(res, nlState.pendingAction === "queue");
        }
      } catch (err) {
        if (seq !== nlState.seq) return;
        nlState.analyzed = true;
        nlState.pendingAction = null;
        showToast(err.message);
        renderNlResult(
          {
            ok: false,
            ready: false,
            summary: [],
            questions: [],
            validation_error: err.message,
          },
          false
        );
      }
    };

    const acceptActiveNlSuggestion = () => {
      const q = getActiveNlQuestion(nlState.result);
      const sug = getSingleSuggestion(q);
      if (!q || !sug) return false;
      nlState.answers[q.id] = sug.value;
      nlState.dismissed.delete(q.id);
      runNlCheckAndMaybeSave({ openFloat: true });
      return true;
    };

    const dismissActiveNlQuestion = () => {
      const q = getActiveNlQuestion(nlState.result);
      if (!q) return false;
      if (q.no_action === "supplement") {
        const customBox = nlVimFloat?.querySelector("[data-nl-custom-box]");
        const customInput = nlVimFloat?.querySelector("[data-nl-custom-input]");
        customBox?.classList.remove("hidden");
        if (customInput) {
          customInput.placeholder = `补充说明「${q.highlight || ""}」的意思，按 Enter 确认`;
          customInput.focus();
        }
        return true;
      }
      if (q.no_value !== undefined && q.no_value !== null) {
        nlState.answers[q.id] = q.no_value;
        nlState.dismissed.delete(q.id);
        runNlCheckAndMaybeSave({ openFloat: true });
        return true;
      }
      nlState.dismissed.add(q.id);
      const remaining = getPendingNlQuestions(nlState.result);
      if (remaining.length) {
        renderNlFloat(nlState.result, true);
      } else {
        renderNlFloat(nlState.result, false);
        if (nlState.result?.ready && nlState.pendingAction) {
          persistNlPlan(nlState.result, nlState.pendingAction === "queue");
        } else {
          nlState.pendingAction = null;
        }
      }
      return true;
    };

    const submitNlSupplement = (extraText) => {
      const trimmed = (extraText || "").trim();
      if (!trimmed || !nlInput) return;
      const base = nlInput.value.trim();
      const sep = !base ? "" : /[，,。；;\n]$/.test(base) ? "" : "，";
      nlInput.value = `${base}${sep}${trimmed}`;
      nlState.dismissed.clear();
      runNlCheckAndMaybeSave({ openFloat: true });
    };

    const triggerNlSave = (addToQueue) => {
      nlState.pendingAction = addToQueue ? "queue" : "save";
      nlState.dismissed.clear();
      runNlCheckAndMaybeSave({ openFloat: true });
    };

    const openNlView = () => {
      const activeView = document.querySelector(".view.active");
      const activeId = activeView?.id?.replace(/^view-/, "") || "overview";
      if (activeId !== "nl") nlState.prevView = activeId;
      nlState.answers = {};
      nlState.dismissed = new Set();
      nlState.result = null;
      nlState.analyzed = false;
      nlState.pendingAction = null;
      nlState.nameTouched = false;
      if (nlInput) nlInput.value = "";
      if (nlNameInput) nlNameInput.value = "";
      renderNlResult(null, false);
      switchView("nl");
      nlInput?.focus();
    };

    const closeNlView = () => {
      nlState.pendingAction = null;
      nlFloatOverlay?.classList.add("hidden");
      switchView(nlState.prevView || "overview");
    };

    $("#btn-open-nl-scripts")?.addEventListener("click", openNlView);
    btnNlBack?.addEventListener("click", closeNlView);
    btnNlSaveOnly?.addEventListener("click", () => triggerNlSave(false));
    btnNlSaveQueue?.addEventListener("click", () => triggerNlSave(true));
    nlFloatCounter?.addEventListener("click", () => {
      nlState.dismissed.clear();
      renderNlFloat(nlState.result, true);
    });
    nlInput?.addEventListener("input", () => {
      nlState.answers = {};
      nlState.dismissed.clear();
      nlState.analyzed = false;
      nlState.pendingAction = null;
      renderNlResult(null, false);
    });
    nlInput?.addEventListener("keydown", (ev) => {
      if ((ev.metaKey || ev.ctrlKey) && (ev.key.toLowerCase() === "s" || ev.key === "Enter")) {
        ev.preventDefault();
        triggerNlSave(false);
        return;
      }
      if (ev.key === "Escape" && !isNlFloatOpen()) {
        ev.preventDefault();
        ev.stopPropagation();
        closeNlView();
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (!isNlFloatOpen()) return;
      const activeEl = document.activeElement;
      if (activeEl && activeEl.matches("[data-nl-custom-input]")) return;
      if (ev.key === "Enter") {
        ev.preventDefault();
        ev.stopPropagation();
        acceptActiveNlSuggestion();
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        ev.stopPropagation();
        dismissActiveNlQuestion();
      }
    });
    nlNameInput?.addEventListener("input", () => {
      nlState.nameTouched = Boolean(nlNameInput.value.trim());
    });
    $$(".nl-preset-btn[data-nl-example]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!nlInput) return;
        nlInput.value = btn.dataset.nlExample || "";
        nlState.answers = {};
        nlState.dismissed.clear();
        nlState.analyzed = false;
        nlState.pendingAction = null;
        nlState.nameTouched = false;
        renderNlResult(null, false);
        nlInput.focus();
      });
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
