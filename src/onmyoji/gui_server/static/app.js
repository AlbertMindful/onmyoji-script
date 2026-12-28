(() => {
  const TOKEN_KEY = "onmyoji_gui_token";
  const THEME_KEY = "onmyoji_gui_theme";
  const VIM_KEY = "onmyoji_gui_vim";
  const SCRIPT_PREFIX = "script:";

  const DEFAULT_SOUL_DUNGEONS = [
    {
      value: "八岐大蛇",
      label: "八岐大蛇",
      default_stage: "悲鸣",
      stages: [
        { label: "壹层", value: "壹层" },
        { label: "贰层", value: "贰层" },
        { label: "叁层", value: "叁层" },
        { label: "肆层", value: "肆层" },
        { label: "伍层", value: "伍层" },
        { label: "陆层", value: "陆层" },
        { label: "柒层", value: "柒层" },
        { label: "捌层", value: "捌层" },
        { label: "玖层", value: "玖层" },
        { label: "拾层", value: "拾层" },
        { label: "悲鸣", value: "悲鸣" },
        { label: "神罚", value: "神罚" },
      ],
    },
    { value: "业原火", label: "业原火", default_stage: "痴之阵", stages: [{ label: "贪之阵", value: "贪之阵" }, { label: "嗔之阵", value: "嗔之阵" }, { label: "痴之阵", value: "痴之阵" }] },
    { value: "日轮之陨", label: "日轮之陨", default_stage: "参层", stages: [{ label: "壹层", value: "壹层" }, { label: "贰层", value: "贰层" }, { label: "参层", value: "参层" }] },
    { value: "永生之海", label: "永生之海", default_stage: "肆层", stages: [{ label: "壹层", value: "壹层" }, { label: "贰层", value: "贰层" }, { label: "叁层", value: "叁层" }, { label: "肆层", value: "肆层" }] },
  ];

  const DEFAULT_AWAKENING_STAGES = [
    "壹层", "贰层", "叁层", "肆层", "伍层", "陆层", "柒层", "捌层", "玖层", "拾层",
  ].map((s) => ({ label: s, value: s }));

  const state = {
    token: "",
    snapshot: null,
    meta: {
      soul_dungeons: DEFAULT_SOUL_DUNGEONS,
      awakening_stages: DEFAULT_AWAKENING_STAGES,
      script_api_docs: "",
      log_file: "",
    },
    scripts: [],
    defaultTemplate: "",
    selectedScript: null,
    isNewScript: false,
    editingTaskIndex: null,
    logs: [],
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
    state.toastTimer = setTimeout(() => el.classList.add("hidden"), 2600);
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

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(THEME_KEY, theme);
    const label = $("#theme-label");
    if (label) label.textContent = theme === "dark" ? "浅色主题" : "深色主题";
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
  // 滑动导航与分段器动画定位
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

    $$(".nav-item[data-view]").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.view === viewName)
    );
    $$(".mobile-tab[data-view]").forEach((btn) =>
      btn.classList.toggle("active", btn.dataset.view === viewName)
    );
    syncNavIndicator();

    if (viewName === "scripts") {
      loadScripts();
    } else if (viewName === "logs") {
      loadLogs();
    }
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
    hero.className = `card hero-card state-${pillClass}`;
    $("#hero-scene").textContent = `当前场景 · ${snap.current_scene || "—"}`;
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
      startStopBtn.className = "danger-btn";
      startStopBtn.disabled = true;
      startStopIcon.textContent = "…";
      startStopLabel.textContent = "正在停止";
    } else if (snap.is_running) {
      startStopBtn.className = "danger-btn";
      startStopBtn.disabled = false;
      startStopIcon.textContent = "■";
      startStopLabel.textContent = "停止";
    } else {
      startStopBtn.className = "primary-btn";
      startStopBtn.disabled = false;
      startStopIcon.textContent = "▶";
      startStopLabel.textContent = "启动";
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
    $("#btn-submit-task").disabled = snap.is_running;
    renderQueue(tasks, snap.is_running);
  }

  const STATUS_TEXT = {
    pending: "待执行",
    running: "运行中",
    paused: "已暂停",
    completed: "已完成",
    failed: "失败",
    stopped: "已停止",
  };

  function renderQueue(tasks, isRunning) {
    const container = $("#queue-list");
    if (!tasks.length) {
      container.innerHTML =
        '<div class="queue-empty">暂无任务，在左侧选择任务或自定义脚本后点击「+ 添加到执行顺序」</div>';
      return;
    }

    container.innerHTML = "";
    tasks.forEach((task, idx) => {
      const row = document.createElement("div");
      row.className = `queue-item status-${task.status}${state.editingTaskIndex === idx ? " is-editing" : ""}`;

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

      const editBtn = document.createElement("button");
      editBtn.className = "icon-btn";
      editBtn.title = "编辑参数";
      editBtn.textContent = "✎";
      editBtn.disabled = isRunning;
      editBtn.addEventListener("click", () => beginEditTask(idx, task));

      const upBtn = document.createElement("button");
      upBtn.className = "icon-btn";
      upBtn.title = "上移";
      upBtn.textContent = "↑";
      upBtn.disabled = isRunning || idx === 0;
      upBtn.addEventListener("click", () => moveTask(idx, -1));

      const downBtn = document.createElement("button");
      downBtn.className = "icon-btn";
      downBtn.title = "下移";
      downBtn.textContent = "↓";
      downBtn.disabled = isRunning || idx === tasks.length - 1;
      downBtn.addEventListener("click", () => moveTask(idx, 1));

      const delBtn = document.createElement("button");
      delBtn.className = "icon-btn danger";
      delBtn.title = "删除";
      delBtn.textContent = "×";
      delBtn.disabled = isRunning;
      delBtn.addEventListener("click", () => deleteTask(idx));

      actions.append(editBtn, upBtn, downBtn, delBtn);
      row.append(left, actions);
      container.append(row);
    });
  }

  // ------------------------------------------------------------------
  // 完整 TUI 对齐任务配置表单
  // ------------------------------------------------------------------
  function refreshTaskTypeDropdown() {
    const sel = $("#task-type-select");
    const prev = sel.value;
    const builtins = [
      ["exploration", "探索副本"],
      ["realm_raid", "结界突破"],
      ["soul_zone", "御魂副本"],
      ["awakening_zone", "觉醒材料"],
      ["wanted_quests", "悬赏封印"],
      ["secret_zone", "秘闻副本"],
      ["shikigami_challenge", "式神挑战"],
      ["equip_souls", "装备御魂"],
    ];
    sel.innerHTML = "";
    builtins.forEach(([val, label]) => {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = label;
      sel.append(opt);
    });
    if (state.scripts.length) {
      const group = document.createElement("optgroup");
      group.label = "自定义 .oas 脚本";
      state.scripts.forEach((s) => {
        const opt = document.createElement("option");
        opt.value = `${SCRIPT_PREFIX}${s.name}`;
        opt.textContent = `📜 ${s.name}`;
        group.append(opt);
      });
      sel.append(group);
    }
    const valid = Array.from(sel.options).some((o) => o.value === prev);
    sel.value = valid ? prev : "exploration";
    renderTaskForm(sel.value);
  }

  function bonusCheckboxesHtml(includeSoul, includeAwakening, selected = []) {
    const set = new Set(selected || []);
    const chips = [];
    if (includeSoul) {
      chips.push(["soul", "御魂"]);
    }
    if (includeAwakening) {
      chips.push(["awakening", "觉醒"]);
    }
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

    if (rawType.startsWith(SCRIPT_PREFIX)) {
      const name = rawType.slice(SCRIPT_PREFIX.length);
      const found = state.scripts.find((s) => s.name === name);
      const code = found ? found.code : "";
      box.innerHTML = `
        <div class="script-preview-box">${highlightOasCode(code || "# 空脚本")}</div>
        <button type="button" id="btn-jump-edit-script" class="secondary-btn sm">✎ 在脚本工坊编辑「${escapeHtml(name)}」</button>
      `;
      $("#btn-jump-edit-script")?.addEventListener("click", () => {
        switchView("scripts");
        selectScript(name);
      });
      return;
    }

    if (rawType === "exploration") {
      const buffs = new Set(cfg.target_buffs || []);
      const diff = cfg.difficulty === "普通" ? "普通" : "困难";
      const chapters = cfg.max_chapters ?? 2;
      const maxStamina = cfg.max_stamina_consume ?? "";
      const stopFull = cfg.stop_on_realm_tickets_full ?? true;
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>章节难度</span>
            <select id="f-difficulty" class="select-input">
              <option value="困难" ${diff === "困难" ? "selected" : ""}>困难</option>
              <option value="普通" ${diff === "普通" ? "selected" : ""}>普通</option>
            </select>
          </label>
          <label class="field"><span>刷取轮数（0=不限）</span>
            <input id="f-chapters" class="text-input" type="number" min="0" value="${chapters}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>体力上限</span>
            <input id="f-max-stamina" class="text-input" type="number" min="1" placeholder="留空不限" value="${maxStamina}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="text-input" placeholder="如：分组/阵容 或 阵容名" value="${escapeHtml(cfg.preset_team || "")}" />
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
            <input id="f-rounds" class="text-input" type="number" min="0" value="${cfg.max_rounds ?? 0}" />
          </label>
          <label class="field"><span>同人最多尝试次数</span>
            <input id="f-attempts" class="text-input" type="number" min="1" max="5" value="${cfg.max_attempts_per_target ?? 2}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>最少留券</span>
            <input id="f-min-tickets" class="text-input" type="number" min="0" value="${cfg.min_tickets ?? 1}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="text-input" placeholder="如：分组/阵容 或 阵容名" value="${escapeHtml(cfg.preset_team || "")}" />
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
            <select id="f-dungeon" class="select-input">
              ${dungeons
                .map(
                  (d) =>
                    `<option value="${escapeHtml(d.value)}" ${d.value === dungeonVal ? "selected" : ""}>${escapeHtml(d.label)}</option>`
                )
                .join("")}
            </select>
          </label>
          <label class="field"><span>目标层数</span>
            <select id="f-stage" class="select-input"></select>
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>刷取场数（0=不限）</span>
            <input id="f-battles" class="text-input" type="number" min="0" value="${cfg.max_battles ?? 20}" />
          </label>
          <label class="field"><span>体力上限</span>
            <input id="f-max-stamina" class="text-input" type="number" min="1" placeholder="留空不限" value="${cfg.max_stamina_consume ?? ""}" />
          </label>
        </div>
        <label class="field"><span>使用阵容</span>
          <input id="f-preset-team" class="text-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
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
            <select id="f-dungeon" class="select-input">
              ${["火麒麟", "风麒麟", "水麒麟", "雷麒麟"]
                .map((d) => `<option value="${d}" ${d === dungeonVal ? "selected" : ""}>${d}</option>`)
                .join("")}
            </select>
          </label>
          <label class="field"><span>目标层数</span>
            <select id="f-stage" class="select-input">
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
            <input id="f-battles" class="text-input" type="number" min="0" value="${cfg.max_battles ?? 20}" />
          </label>
          <label class="field"><span>体力上限</span>
            <input id="f-max-stamina" class="text-input" type="number" min="1" placeholder="留空不限" value="${cfg.max_stamina_consume ?? ""}" />
          </label>
        </div>
        <label class="field"><span>使用阵容</span>
          <input id="f-preset-team" class="text-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
        </label>
        ${bonusCheckboxesHtml(false, true, cfg.bonuses)}
      `;
    } else if (rawType === "wanted_quests") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>最多悬赏数（1~4）</span>
            <input id="f-bounties" class="text-input" type="number" min="1" max="10" value="${cfg.max_bounties ?? 4}" />
          </label>
          <label class="field"><span>总战斗上限（0=不限）</span>
            <input id="f-battles" class="text-input" type="number" min="0" value="${cfg.max_battles ?? 0}" />
          </label>
        </div>
        <label class="field"><span>使用阵容</span>
          <input id="f-preset-team" class="text-input" placeholder="留空沿用各副本当前阵容" value="${escapeHtml(cfg.preset_team || "")}" />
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
            <input id="f-zone-name" class="text-input" placeholder="留空=左上每周百战/竞速" value="${escapeHtml(cfg.zone_name || "")}" />
          </label>
          <label class="field"><span>目标层数</span>
            <input id="f-stage" class="text-input" placeholder="留空=当前高亮层(壹~拾)" value="${escapeHtml(cfg.stage || "")}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>战斗次数（0=不限）</span>
            <input id="f-battles" class="text-input" type="number" min="0" value="${cfg.max_battles ?? 10}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="text-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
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
            <input id="f-chapter-name" class="text-input" placeholder="留空=当前章节(如:第五章)" value="${escapeHtml(cfg.chapter_name || "")}" />
          </label>
          <label class="field"><span>式神名称</span>
            <input id="f-shiki-name" class="text-input" placeholder="留空=当前选中式神" value="${escapeHtml(cfg.shikigami_name || "")}" />
          </label>
        </div>
        <div class="field-row">
          <label class="field"><span>挑战次数</span>
            <input id="f-battles" class="text-input" type="number" min="0" value="${cfg.max_battles ?? 1}" />
          </label>
          <label class="field"><span>使用阵容</span>
            <input id="f-preset-team" class="text-input" placeholder="留空不切，如：分组/阵容" value="${escapeHtml(cfg.preset_team || "")}" />
          </label>
        </div>
      `;
    } else if (rawType === "equip_souls") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>分组名称</span>
            <input id="f-group" class="text-input" placeholder="留空=当前分组(如:常用/御魂)" value="${escapeHtml(cfg.group_name || "")}" />
          </label>
          <label class="field"><span>阵容名称（必填）</span>
            <input id="f-team" class="text-input" placeholder="如：常用输出/魂土" value="${escapeHtml(cfg.team_name || "")}" />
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

  function collectTaskPayload() {
    const rawType = $("#task-type-select").value;
    if (rawType.startsWith(SCRIPT_PREFIX)) {
      return {
        task_type: "custom_script",
        config: { name: rawType.slice(SCRIPT_PREFIX.length) },
      };
    }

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
    return { task_type: rawType, config };
  }

  function beginEditTask(idx, task) {
    state.editingTaskIndex = idx;
    const sel = $("#task-type-select");
    const targetVal =
      task.task_type === "custom_script"
        ? `${SCRIPT_PREFIX}${task.config?.name || ""}`
        : task.task_type;
    if (Array.from(sel.options).some((o) => o.value === targetVal)) {
      sel.value = targetVal;
    }
    renderTaskForm(sel.value, task.config || {});
    $("#editing-badge").classList.remove("hidden");
    $("#btn-cancel-edit").classList.remove("hidden");
    $("#btn-submit-task").textContent = `保存第 ${idx + 1} 项修改`;
    renderQueue(state.snapshot?.tasks || [], Boolean(state.snapshot?.is_running));
  }

  function cancelEditTask() {
    state.editingTaskIndex = null;
    $("#editing-badge").classList.add("hidden");
    $("#btn-cancel-edit").classList.add("hidden");
    $("#btn-submit-task").textContent = "+ 添加到执行顺序";
    renderQueue(state.snapshot?.tasks || [], Boolean(state.snapshot?.is_running));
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

  async function deleteTask(index) {
    try {
      if (state.editingTaskIndex === index) cancelEditTask();
      const snap = await apiFetch(`/api/queue/tasks/${index}`, { method: "DELETE" });
      renderState(snap);
      showToast("已移除任务");
    } catch (err) {
      showToast(err.message);
    }
  }

  // ------------------------------------------------------------------
  // .oas 实时语法高亮引擎（与 TUI _highlight_oas_line 完全一致）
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

  const OAS_TOKEN_RE =
    /(#[^\n]*)|(f?(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'))|\b(stop\s+when|return\s+courtyard|shutdown\s+emulator|tickets\s+full|tickets\s+empty)\b|\b(\d{1,2}:\d{2})\b|\b(\d+(?:\.\d+)?(?:ms|min|s|m|h|x))\b|\b(\d+\.\d+|\d+)\b|(->|>=|<=|==|!=|[+\-*/%<>=])|\b([A-Za-z_][A-Za-z0-9_]*)\b/g;

  function highlightOasLine(line) {
    let out = "";
    let last = 0;
    OAS_TOKEN_RE.lastIndex = 0;
    let m;
    while ((m = OAS_TOKEN_RE.exec(line)) !== null) {
      if (m.index > last) {
        out += escapeHtml(line.slice(last, m.index));
      }
      const raw = m[0];
      const nextChar = line[m.index + raw.length] || "";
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
      out += cls ? `<span class="${cls}">${escapeHtml(raw)}</span>` : escapeHtml(raw);
      last = m.index + raw.length;
    }
    if (last < line.length) out += escapeHtml(line.slice(last));
    return out;
  }

  function highlightOasCode(code) {
    return String(code)
      .split("\n")
      .map(highlightOasLine)
      .join("\n");
  }

  function syncCodeEditorVisuals() {
    const ta = $("#script-code-input");
    const pre = $("#code-highlight");
    const gutter = $("#code-gutter");
    const val = ta.value;
    // 末尾补换行保证滚动高度完全对齐
    pre.innerHTML = highlightOasCode(val) + "\n";
    const lineCount = Math.max(1, val.split("\n").length);
    const nums = [];
    for (let i = 1; i <= lineCount; i++) nums.push(i);
    gutter.textContent = nums.join("\n") + "\n";
    syncCodeScroll();
  }

  function syncCodeScroll() {
    const ta = $("#script-code-input");
    const pre = $("#code-highlight");
    const gutter = $("#code-gutter");
    pre.scrollTop = ta.scrollTop;
    pre.scrollLeft = ta.scrollLeft;
    gutter.scrollTop = ta.scrollTop;
  }

  function getCursorRowCol(ta) {
    const pos = ta.selectionStart || 0;
    const before = ta.value.slice(0, pos);
    const lines = before.split("\n");
    return { row: lines.length - 1, col: lines[lines.length - 1].length, pos };
  }

  // ------------------------------------------------------------------
  // 智能补全与语境提示（对齐 TUI /api/scripts/complete）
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

    // 定位在当前光标行附近
    const ta = $("#script-code-input");
    const { row } = getCursorRowCol(ta);
    const lineHeight = 21.45;
    const rawTop = 14 + (row + 1) * lineHeight - ta.scrollTop + 4;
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
    const newVal = lines.join("\n");
    ta.value = newVal;

    let newPos = 0;
    for (let i = 0; i < row; i++) newPos += lines[i].length + 1;
    newPos += startCol + insertText.length;
    ta.focus();
    ta.setSelectionRange(newPos, newPos);

    hideCompletions();
    syncCodeEditorVisuals();
    scheduleLiveValidate(false);
    requestCompletions(false, true);
  }

  function requestCompletions(explicit = false, hintOnly = false) {
    clearTimeout(state.completeTimer);
    const ta = $("#script-code-input");
    const run = async () => {
      const seq = ++state.completeSeq;
      const { row, col } = getCursorRowCol(ta);
      try {
        const res = await apiFetch("/api/scripts/complete", {
          method: "POST",
          body: JSON.stringify({ code: ta.value, row, col, explicit }),
        });
        if (seq !== state.completeSeq) return;
        if (res.hint) {
          $("#script-context-text").textContent = res.hint;
        }
        if (hintOnly) return;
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
    $("#script-hint-text").textContent = text;
    bar.className = `hint-bar${kind ? " " + kind : ""}`;
  }

  function scheduleLiveValidate(immediate = false) {
    clearTimeout(state.validateTimer);
    const code = $("#script-code-input").value;
    if (!code.trim()) {
      state.validateSeq += 1;
      setHint("待输入脚本内容", "");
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
        if (res.ok) {
          const mode = res.mode ? `${res.mode} ` : "";
          setHint(`${mode}语法正常`, "ok");
        } else {
          setHint(`语法错误：${res.error}`, "err");
        }
      } catch {}
    };
    if (immediate) run();
    else state.validateTimer = setTimeout(run, 300);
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
      refreshTaskTypeDropdown();
      if (!state.selectedScript && state.scripts.length && !state.isNewScript) {
        selectScript(state.scripts[0].name);
      }
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderScriptsList() {
    const list = $("#scripts-list");
    list.innerHTML = "";
    if (!state.scripts.length) {
      list.innerHTML = '<div class="queue-empty">暂无自定义脚本，点右上角「+ 新建」开始编写</div>';
      return;
    }
    state.scripts.forEach((item) => {
      const btn = document.createElement("button");
      btn.className = `script-row${state.selectedScript === item.name && !state.isNewScript ? " active" : ""}`;
      const nameSpan = document.createElement("span");
      nameSpan.textContent = item.name;
      btn.append(nameSpan);
      btn.addEventListener("click", () => selectScript(item.name));
      list.append(btn);
    });
  }

  function selectScript(name) {
    const found = state.scripts.find((s) => s.name === name);
    if (!found) return;
    state.selectedScript = found.name;
    state.isNewScript = false;
    $("#script-name-input").value = found.name;
    $("#script-code-input").value = found.code || "";
    $("#btn-delete-script").disabled = false;
    hideCompletions();
    state.vim?.resetBuffer();
    syncCodeEditorVisuals();
    renderScriptsList();
    scheduleLiveValidate(true);
    requestCompletions(false, true);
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

  function renderSimpleMarkdown(md) {
    const escaped = escapeHtml(md || "");
    const blocks = escaped.split(/```[\w]*\n([\s\S]*?)```/g);
    let html = "";
    for (let i = 0; i < blocks.length; i++) {
      if (i % 2 === 1) {
        html += `<pre><code>${blocks[i]}</code></pre>`;
      } else {
        html += blocks[i]
          .replace(/^### (.+)$/gm, "<h3>$1</h3>")
          .replace(/^## (.+)$/gm, "<h2>$1</h2>")
          .replace(/^# (.+)$/gm, "<h1>$1</h1>")
          .replace(/`([^`]+)`/g, "<code>$1</code>")
          .replace(/\n/g, "<br/>");
      }
    }
    return html;
  }

  function openDocsDrawer() {
    $("#docs-content").innerHTML = renderSimpleMarkdown(
      state.meta.script_api_docs || "暂无文档"
    );
    $("#drawer-docs").classList.remove("hidden");
  }

  function closeDocsDrawer() {
    $("#drawer-docs").classList.add("hidden");
  }

  // ------------------------------------------------------------------
  // 日志流（含 DEBUG/INFO/WARN/ERROR + 关键字过滤）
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
    if ($("#chk-log-autoscroll").checked) {
      box.scrollTop = box.scrollHeight;
    }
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
    if ($("#chk-log-autoscroll").checked) {
      box.scrollTop = box.scrollHeight;
    }
  }

  // ------------------------------------------------------------------
  // 手机远程遥控配对弹窗（Cloudflare 公网隧道 + 局域网）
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

    if (tStarting) {
      scheduleTunnelPoll();
    } else {
      stopTunnelPoll();
    }

    let tunnelBadgeText = "未开启";
    let tunnelBadgeClass = "";
    let tunnelSub = "";
    let tunnelBtnHtml = `<button id="btn-tunnel-start" class="primary-btn sm">开启公网隧道</button>`;

    if (tRunning) {
      tunnelBadgeText = "已就绪";
      tunnelBadgeClass = "ok";
      tunnelBtnHtml = `<button id="btn-tunnel-stop" class="ghost-btn sm danger">关闭公网隧道</button>`;
    } else if (tStarting) {
      tunnelBadgeText = "连接中...";
      tunnelBadgeClass = "warn";
      tunnelSub = "正在建立公网隧道...";
      tunnelBtnHtml = `<button id="btn-tunnel-stop" class="ghost-btn sm danger">取消</button>`;
    } else if (tStatus === "error") {
      tunnelBadgeText = "连接失败";
      tunnelBadgeClass = "err";
      tunnelSub = tunnel.error || "连接失败，请检查网络或 cloudflared。";
      tunnelBtnHtml = `<button id="btn-tunnel-start" class="primary-btn sm">重试开启</button>`;
    } else if (tunnel.installed === false) {
      tunnelBadgeText = "未安装";
      tunnelBadgeClass = "warn";
      tunnelSub = "未检测到 cloudflared，请先安装后重试。";
      tunnelBtnHtml = `<button id="btn-tunnel-start" class="secondary-btn sm">重新检测</button>`;
    }

    const endpoints =
      info.remote_endpoints && info.remote_endpoints.length
        ? info.remote_endpoints
        : (info.remote_urls || []).map((url) => ({
            kind: "lan",
            label: "局域网",
            url,
          }));

    const listHtml = endpoints.length
      ? endpoints
          .map(
            (ep) => `
          <div class="pairing-box">
            <div class="pairing-item">
              <span class="pairing-badge kind-${escapeHtml(ep.kind || "other")}">${escapeHtml(ep.label || "网络")}</span>
              <span class="pairing-url mono">${escapeHtml(ep.url)}</span>
            </div>
            <button class="secondary-btn sm" data-copy-text="${escapeHtml(ep.url)}">复制</button>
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
        <button id="btn-reset-token" class="ghost-btn sm danger">重置令牌</button>
      </div>
    `;

    body.querySelectorAll("[data-copy-text]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const text = btn.getAttribute("data-copy-text") || "";
        try {
          await navigator.clipboard.writeText(text);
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
        showToast("配对令牌已重置，旧链接已失效");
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
    const url = state.token
      ? `/api/events?token=${encodeURIComponent(state.token)}`
      : "/api/events";

    const es = new EventSource(url);
    state.sse = es;

    es.onopen = () => {
      badge.textContent = "已连接";
      badge.classList.remove("offline");
    };

    es.addEventListener("state", (ev) => {
      try {
        renderState(JSON.parse(ev.data));
      } catch {}
    });

    es.addEventListener("log", (ev) => {
      try {
        appendLogLine(JSON.parse(ev.data));
      } catch {}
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
  // 事件绑定与快捷键
  // ------------------------------------------------------------------
  function bindEvents() {
    $$(".nav-item[data-view], .mobile-tab[data-view]").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    $("#btn-theme-toggle")?.addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      applyTheme(cur === "dark" ? "light" : "dark");
    });

    $("#btn-open-remote")?.addEventListener("click", openRemoteModal);
    $("#btn-mobile-remote")?.addEventListener("click", openRemoteModal);

    $$("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });

    $("#btn-open-docs").addEventListener("click", openDocsDrawer);
    $("#btn-close-docs").addEventListener("click", closeDocsDrawer);
    $("#drawer-docs").addEventListener("click", (ev) => {
      if (ev.target.id === "drawer-docs") closeDocsDrawer();
    });

    $$(".seg-btn[data-profile]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const profile = btn.dataset.profile;
        try {
          const snap = await apiFetch("/api/schedule", {
            method: "PUT",
            body: JSON.stringify({ profile }),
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

    $("#task-type-select").addEventListener("change", (ev) => {
      renderTaskForm(ev.target.value);
    });

    $("#btn-cancel-edit").addEventListener("click", cancelEditTask);

    $("#btn-submit-task").addEventListener("click", async () => {
      try {
        const payload = collectTaskPayload();
        let snap;
        if (state.editingTaskIndex !== null) {
          snap = await apiFetch(`/api/queue/tasks/${state.editingTaskIndex}`, {
            method: "PUT",
            body: JSON.stringify(payload),
          });
          cancelEditTask();
          showToast("已更新队列任务");
        } else {
          snap = await apiFetch("/api/queue/tasks", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          showToast("已添加到执行顺序");
        }
        renderState(snap);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#btn-clear-queue").addEventListener("click", async () => {
      try {
        cancelEditTask();
        const snap = await apiFetch("/api/queue", { method: "DELETE" });
        renderState(snap);
        showToast("已清空队列");
      } catch (err) {
        showToast(err.message);
      }
    });

    // 脚本编辑器事件
    $("#btn-new-script").addEventListener("click", () => {
      state.isNewScript = true;
      state.selectedScript = null;
      $("#script-name-input").value = "";
      $("#script-code-input").value = state.defaultTemplate || "";
      $("#btn-delete-script").disabled = true;
      hideCompletions();
      state.vim?.resetBuffer();
      syncCodeEditorVisuals();
      renderScriptsList();
      scheduleLiveValidate(true);
      $("#script-name-input").focus();
    });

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
      const label =
        mode === "VISUAL"
          ? visualLinewise
            ? "V-LINE"
            : "VISUAL"
          : mode;
      if (badge) {
        badge.textContent = pending ? `${label} (${pending})` : label;
        const cls =
          mode === "INSERT"
            ? "mode-insert"
            : mode === "VISUAL"
            ? "mode-visual"
            : "mode-normal";
        badge.className = `vim-badge ${cls} mono`;
      }
      if (shell) {
        const sCls =
          mode === "INSERT"
            ? "vim-insert"
            : mode === "VISUAL"
            ? "vim-visual"
            : "vim-normal";
        shell.className = `code-editor-shell ${sCls}`;
      }
    };

    if (window.OnmyojiVim) {
      state.vim = new window.OnmyojiVim.VimController(ta, {
        enabled: localStorage.getItem(VIM_KEY) !== "off",
        onModeChange: syncVimUi,
        onChange: () => {
          syncCodeEditorVisuals();
          scheduleLiveValidate(false);
        },
        onCursorMove: () => {
          requestCompletions(false, true);
        },
        onValidate: (immediate) => scheduleLiveValidate(Boolean(immediate)),
        onHideCompletions: hideCompletions,
      });
    }

    const toggleVimMode = () => {
      if (!state.vim) return;
      const next = !state.vim.enabled;
      state.vim.setEnabled(next);
      localStorage.setItem(VIM_KEY, next ? "on" : "off");
      showToast(next ? "已开启 Vim 模式" : "已切换为常规编辑模式");
    };
    $("#btn-toggle-vim")?.addEventListener("click", toggleVimMode);

    ta.addEventListener("input", () => {
      syncCodeEditorVisuals();
      scheduleLiveValidate(false);
      if (!state.vim || !state.vim.enabled || state.vim.mode === "INSERT") {
        requestCompletions(false, false);
      }
    });
    ta.addEventListener("scroll", syncCodeScroll);
    ta.addEventListener("click", () => {
      hideCompletions();
      if (state.vim && state.vim.enabled && state.vim.mode === "VISUAL") {
        state.vim.setMode("NORMAL");
      }
      requestCompletions(false, true);
    });
    ta.addEventListener("keyup", (ev) => {
      if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(ev.key)) {
        requestCompletions(false, true);
      }
    });
    ta.addEventListener("blur", () => {
      setTimeout(hideCompletions, 120);
    });

    ta.addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") {
        ev.preventDefault();
        saveCurrentScript();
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
      if (state.vim && state.vim.handleKeyDown(ev)) {
        return;
      }
      // Tab 插入 4 空格
      if (ev.key === "Tab") {
        ev.preventDefault();
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        ta.value = ta.value.slice(0, start) + "    " + ta.value.slice(end);
        ta.setSelectionRange(start + 4, start + 4);
        syncCodeEditorVisuals();
        return;
      }
      // Enter 智能缩进（冒号后自动 +4 空格，与 TUI 一致）
      if (ev.key === "Enter") {
        ev.preventDefault();
        const start = ta.selectionStart;
        const end = ta.selectionEnd;
        const before = ta.value.slice(0, start);
        const curLine = before.split("\n").pop() || "";
        const baseIndent = curLine.match(/^\s*/)?.[0] || "";
        const codePart = curLine.split("#")[0].trimEnd();
        const nextIndent = codePart.endsWith(":") ? baseIndent + "    " : baseIndent;
        const insertion = "\n" + nextIndent;
        ta.value = ta.value.slice(0, start) + insertion + ta.value.slice(end);
        const nextPos = start + insertion.length;
        ta.setSelectionRange(nextPos, nextPos);
        syncCodeEditorVisuals();
        scheduleLiveValidate(false);
      }
    });

    $("#btn-save-script").addEventListener("click", saveCurrentScript);
    $("#btn-delete-script").addEventListener("click", async () => {
      const name = state.selectedScript;
      if (!name) return;
      try {
        await apiFetch(`/api/scripts/${encodeURIComponent(name)}`, { method: "DELETE" });
        state.selectedScript = null;
        await loadScripts();
        showToast(`已删除脚本「${name}」`);
      } catch (err) {
        showToast(err.message);
      }
    });

    // 日志事件
    $("#log-level-select").addEventListener("change", loadLogs);
    $("#log-search-input").addEventListener("input", renderFilteredLogs);
    $("#btn-copy-logs").addEventListener("click", async () => {
      const text = $("#logs-container").innerText || "";
      try {
        await navigator.clipboard.writeText(text);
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

    // 全局快捷键（1/2/3 切视图，F1 帮助文档，F2 切换 Vim，Esc 关抽屉/弹窗）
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
        if (!$("#drawer-docs").classList.contains("hidden")) closeDocsDrawer();
        closeModal("modal-remote");
        return;
      }
      if (!inInput) {
        if (ev.key === "1") switchView("overview");
        else if (ev.key === "2") switchView("scripts");
        else if (ev.key === "3") switchView("logs");
      }
    });

    window.addEventListener("resize", syncNavIndicator);
  }

  async function bootstrap() {
    initToken();
    applyTheme(localStorage.getItem(THEME_KEY) || "dark");
    bindEvents();
    syncNavIndicator();
    renderTaskForm("exploration");
    syncCodeEditorVisuals();

    try {
      const [meta, snap, scriptsData] = await Promise.all([
        apiFetch("/api/meta").catch(() => null),
        apiFetch("/api/state"),
        apiFetch("/api/scripts").catch(() => ({ scripts: [], default_template: "" })),
      ]);
      if (meta) {
        state.meta = Object.assign(state.meta, meta);
        if (meta.log_file) {
          $("#log-file-hint").textContent = meta.log_file;
        }
      }
      state.scripts = scriptsData.scripts || [];
      state.defaultTemplate = scriptsData.default_template || "";
      refreshTaskTypeDropdown();
      renderState(snap);
      connectSSE();
    } catch {
      // 401 时已自动弹出远程配对验证框
    }
  }

  bootstrap();
})();
