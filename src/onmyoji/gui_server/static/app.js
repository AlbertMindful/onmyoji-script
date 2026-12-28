(() => {
  const TOKEN_KEY = "onmyoji_gui_token";
  const THEME_KEY = "onmyoji_gui_theme";

  const state = {
    token: "",
    snapshot: null,
    scripts: [],
    defaultTemplate: "",
    selectedScript: null,
    isNewScript: false,
    sse: null,
    reconnectTimer: null,
    toastTimer: null,
    validateTimer: null,
    validateSeq: 0,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  function showToast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.remove("hidden");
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

  function initTheme() {
    const saved = localStorage.getItem(THEME_KEY) || "dark";
    applyTheme(saved);
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem(THEME_KEY, theme);
    const label = $("#theme-label");
    if (label) {
      label.textContent = theme === "dark" ? "浅色主题" : "深色主题";
    }
  }

  async function apiFetch(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (state.token) {
      headers["Authorization"] = `Bearer ${state.token}`;
    }
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const resp = await fetch(path, { ...options, headers });
    if (resp.status === 401) {
      openModal("modal-auth");
      throw new Error("需要有效的远程配对令牌");
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `请求失败 (${resp.status})`);
    }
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

    if (viewName === "scripts") {
      loadScripts();
    } else if (viewName === "logs") {
      loadLogs();
    }
  }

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
    $("#status-pill-text").textContent = isResting
      ? "托管休整"
      : snap.run_state_label || "待机";

    const hero = $("#hero-card");
    hero.className = `card hero-card state-${pillClass}`;
    $("#hero-scene").textContent = `当前场景 · ${snap.current_scene || "—"}`;
    $("#hero-progress").textContent = progress;
    $("#hero-task").textContent = snap.current_task_name
      ? `任务：${snap.current_task_name} (${snap.current_index + 1}/${snap.total_tasks})`
      : snap.last_stop_reason
      ? `上次结束：${snap.last_stop_reason}`
      : "任务：—";

    $("#metric-elapsed").textContent = snap.elapsed_display || "00:00:00";
    $("#metric-battles").textContent = `${snap.total_battles || 0} (${snap.total_wins || 0}胜)`;
    $("#metric-stamina").textContent = snap.stamina_display || "—";
    $("#metric-eta").textContent = snap.stamina_eta || "—";
    $("#metric-tickets").textContent =
      snap.realm_tickets !== null && snap.realm_tickets !== undefined
        ? String(snap.realm_tickets)
        : "—";

    $$(".seg-btn[data-profile]").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.profile === snap.schedule_profile);
    });

    const startStopBtn = $("#btn-start-stop");
    if (snap.is_running) {
      startStopBtn.textContent = "停止";
      startStopBtn.className = "danger-btn";
    } else {
      startStopBtn.textContent = "启动";
      startStopBtn.className = "primary-btn";
    }

    const pauseBtn = $("#btn-pause");
    pauseBtn.disabled = !snap.is_running;
    pauseBtn.textContent = snap.is_paused ? "恢复" : "暂停";

    const chk = $("#chk-return-courtyard");
    chk.checked = Boolean(snap.return_to_courtyard);
    chk.disabled = snap.is_running;

    $("#btn-clear-queue").disabled = snap.is_running || (snap.tasks || []).length === 0;
    renderQueue(snap.tasks || [], snap.is_running);
  }

  const STATUS_TEXT = {
    pending: "待执行",
    running: "进行中",
    completed: "已完成",
    failed: "失败",
    stopped: "已停止",
  };

  function renderQueue(tasks, isRunning) {
    const container = $("#queue-list");
    if (!tasks.length) {
      container.innerHTML =
        '<div class="queue-empty">队列为空，点击右上角「+ 添加任务」编排挂机流程。</div>';
      return;
    }

    container.innerHTML = "";
    tasks.forEach((task, idx) => {
      const row = document.createElement("div");
      row.className = `queue-item status-${task.status}`;

      const left = document.createElement("div");
      left.className = "queue-item-left";

      const indexEl = document.createElement("span");
      indexEl.className = "queue-index mono";
      indexEl.textContent = String(idx + 1);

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

      actions.append(upBtn, downBtn, delBtn);
      row.append(left, actions);
      container.append(row);
    });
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
      const snap = await apiFetch(`/api/queue/tasks/${index}`, { method: "DELETE" });
      renderState(snap);
      showToast("已移除任务");
    } catch (err) {
      showToast(err.message);
    }
  }

  function renderDynamicTaskFields() {
    const type = $("#new-task-type").value;
    const box = $("#dynamic-task-fields");
    if (type === "exploration") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>难度</span>
            <select id="f-difficulty" class="select-input">
              <option value="困难" selected>困难</option>
              <option value="普通">普通</option>
            </select>
          </label>
          <label class="field"><span>最多章节数（0=不限）</span><input id="f-chapters" class="text-input" type="number" min="0" value="3" /></label>
        </div>
        <div class="checkbox-row">
          <label><input type="checkbox" id="f-stop-tickets" checked /> 突破券满时停止</label>
          <label><input type="checkbox" id="f-bonus-exp" checked /> 经验加成</label>
          <label><input type="checkbox" id="f-bonus-gold" /> 金币加成</label>
        </div>
      `;
    } else if (type === "realm_raid") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>最多轮数（0=清完）</span><input id="f-rounds" class="text-input" type="number" min="0" value="0" /></label>
          <label class="field"><span>单目标重试次数</span><input id="f-attempts" class="text-input" type="number" min="1" max="5" value="2" /></label>
        </div>
      `;
    } else if (type === "soul_zone") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>副本类型</span>
            <select id="f-dungeon" class="select-input">
              <option value="八岐大蛇" selected>八岐大蛇</option>
              <option value="业原火">业原火</option>
              <option value="日轮之陨">日轮之陨</option>
              <option value="永生之海">永生之海</option>
            </select>
          </label>
          <label class="field"><span>层数（如 悲鸣 / 拾层）</span><input id="f-stage" class="text-input" value="悲鸣" /></label>
        </div>
        <label class="field"><span>目标场次</span><input id="f-battles" class="text-input" type="number" min="0" value="30" /></label>
        <div class="checkbox-row">
          <label><input type="checkbox" id="f-bonus-soul" checked /> 自动开关御魂加成</label>
        </div>
      `;
    } else if (type === "awakening_zone") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>麒麟类型</span>
            <select id="f-dungeon" class="select-input">
              <option value="火麒麟">火麒麟</option>
              <option value="风麒麟">风麒麟</option>
              <option value="水麒麟">水麒麟</option>
              <option value="雷麒麟">雷麒麟</option>
            </select>
          </label>
          <label class="field"><span>层数</span><input id="f-stage" class="text-input" value="拾层" /></label>
        </div>
        <label class="field"><span>目标场次</span><input id="f-battles" class="text-input" type="number" min="0" value="20" /></label>
      `;
    } else if (type === "wanted_quests") {
      box.innerHTML = `
        <label class="field"><span>最多处理悬赏数</span><input id="f-bounties" class="text-input" type="number" min="1" max="10" value="4" /></label>
      `;
    } else if (type === "secret_zone") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>秘闻副本名</span><input id="f-zone-name" class="text-input" placeholder="如：山兔大暴走" /></label>
          <label class="field"><span>层数</span><input id="f-stage" class="text-input" placeholder="如：拾层" /></label>
        </div>
        <label class="field"><span>目标场次</span><input id="f-battles" class="text-input" type="number" min="0" value="10" /></label>
      `;
    } else if (type === "shikigami_challenge") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>章节名</span><input id="f-chapter-name" class="text-input" placeholder="如：第二十八章" /></label>
          <label class="field"><span>式神名</span><input id="f-shiki-name" class="text-input" placeholder="如：跳跳弟弟" /></label>
        </div>
        <label class="field"><span>目标场次</span><input id="f-battles" class="text-input" type="number" min="0" value="1" /></label>
      `;
    } else if (type === "equip_souls") {
      box.innerHTML = `
        <div class="field-row">
          <label class="field"><span>预设分组（可选）</span><input id="f-group" class="text-input" placeholder="如：探索" /></label>
          <label class="field"><span>预设阵容名</span><input id="f-team" class="text-input" placeholder="如：困难28" /></label>
        </div>
      `;
    } else if (type === "custom_script") {
      const options = state.scripts
        .map((s) => `<option value="${escapeHtml(s.name)}">${escapeHtml(s.name)}</option>`)
        .join("");
      box.innerHTML = `
        <label class="field"><span>选择 .oas 脚本</span>
          <select id="f-script-name" class="select-input full-width">${options || '<option value="">暂无可用脚本</option>'}</select>
        </label>
      `;
    }
  }

  function collectTaskPayload() {
    const taskType = $("#new-task-type").value;
    const config = {};
    if (taskType === "exploration") {
      config.difficulty = $("#f-difficulty")?.value || "困难";
      config.max_chapters = Number($("#f-chapters")?.value || 3);
      config.stop_on_realm_tickets_full = Boolean($("#f-stop-tickets")?.checked);
      const bonuses = [];
      if ($("#f-bonus-exp")?.checked) bonuses.push("exp");
      if ($("#f-bonus-gold")?.checked) bonuses.push("gold");
      config.bonuses = bonuses;
    } else if (taskType === "realm_raid") {
      config.max_rounds = Number($("#f-rounds")?.value || 0);
      config.max_attempts_per_target = Number($("#f-attempts")?.value || 2);
    } else if (taskType === "soul_zone") {
      config.dungeon = $("#f-dungeon")?.value || "八岐大蛇";
      config.stage = ($("#f-stage")?.value || "悲鸣").trim();
      config.max_battles = Number($("#f-battles")?.value || 30);
      config.bonuses = $("#f-bonus-soul")?.checked ? ["soul"] : [];
    } else if (taskType === "awakening_zone") {
      config.dungeon = $("#f-dungeon")?.value || "火麒麟";
      config.stage = ($("#f-stage")?.value || "拾层").trim();
      config.max_battles = Number($("#f-battles")?.value || 20);
    } else if (taskType === "wanted_quests") {
      config.max_bounties = Number($("#f-bounties")?.value || 4);
    } else if (taskType === "secret_zone") {
      config.zone_name = ($("#f-zone-name")?.value || "").trim();
      config.stage = ($("#f-stage")?.value || "").trim();
      config.max_battles = Number($("#f-battles")?.value || 10);
    } else if (taskType === "shikigami_challenge") {
      config.chapter_name = ($("#f-chapter-name")?.value || "").trim();
      config.shikigami_name = ($("#f-shiki-name")?.value || "").trim();
      config.max_battles = Number($("#f-battles")?.value || 1);
    } else if (taskType === "equip_souls") {
      config.group_name = ($("#f-group")?.value || "").trim();
      config.team_name = ($("#f-team")?.value || "").trim();
    } else if (taskType === "custom_script") {
      config.name = $("#f-script-name")?.value || "";
    }
    return { task_type: taskType, config };
  }

  async function loadScripts() {
    try {
      const data = await apiFetch("/api/scripts");
      state.scripts = data.scripts || [];
      state.defaultTemplate = data.default_template || "";
      renderScriptsList();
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
      list.innerHTML =
        '<div class="queue-empty">暂无自定义脚本，点击右上角「新建」创建。</div>';
      return;
    }
    state.scripts.forEach((item) => {
      const btn = document.createElement("button");
      btn.className = `script-row${state.selectedScript === item.name && !state.isNewScript ? " active" : ""}`;
      const nameSpan = document.createElement("span");
      nameSpan.className = "script-row-name";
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
    $("#script-name-input").readOnly = false;
    $("#script-code-input").value = found.code || "";
    $("#script-code-input").readOnly = false;
    $("#btn-save-script").disabled = false;
    $("#btn-delete-script").disabled = false;
    renderScriptsList();
    scheduleLiveValidate(true);
  }

  function setHint(text, kind) {
    const bar = $("#script-hint-bar");
    bar.textContent = text;
    bar.className = `hint-bar${kind ? " " + kind : ""}`;
  }

  function scheduleLiveValidate(immediate = false) {
    clearTimeout(state.validateTimer);
    const code = $("#script-code-input").value;
    if (!code.trim()) {
      state.validateSeq += 1;
      setHint(
        "提示：支持 schedule 档位切换、elapsed / wall_elapsed 耗时与 after / between 时段条件",
        ""
      );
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
          setHint("语法正确", "ok");
        } else {
          setHint(`语法错误：${res.error}`, "err");
        }
      } catch {
        // 网络异常或未鉴权时静默忽略，不打扰输入
      }
    };
    if (immediate) {
      run();
    } else {
      state.validateTimer = setTimeout(run, 320);
    }
  }

  async function loadLogs() {
    const minLevel = Number($("#log-level-select").value || 20);
    try {
      const data = await apiFetch(`/api/logs?min_level=${minLevel}&limit=150`);
      const box = $("#logs-container");
      box.innerHTML = "";
      (data.logs || []).forEach((entry) => appendLogLine(entry, false));
      box.scrollTop = box.scrollHeight;
    } catch (err) {
      showToast(err.message);
    }
  }

  function appendLogLine(entry, autoScroll = true) {
    const minLevel = Number($("#log-level-select").value || 20);
    if ((entry.level_no || 20) < minLevel) return;
    const box = $("#logs-container");
    const div = document.createElement("div");
    div.className = `log-line ${entry.level || "INFO"}`;
    div.textContent = entry.formatted || entry.message || "";
    box.append(div);
    while (box.children.length > 300) {
      box.removeChild(box.firstChild);
    }
    if (autoScroll) {
      box.scrollTop = box.scrollHeight;
    }
  }

  async function openRemoteModal() {
    openModal("modal-remote");
    const body = $("#remote-pairing-body");
    body.innerHTML = '<p class="muted">正在读取本机网络地址...</p>';
    try {
      const info = await apiFetch("/api/pairing");
      if (!info.remote_enabled) {
        body.innerHTML = `
          <p class="muted">当前仅限本机访问，手机远程遥控尚未开启。</p>
          <p class="muted">在电脑终端使用以下命令启动即可开启局域网 / Tailscale 手机遥控：</p>
          <code class="code-chip mono">.venv/bin/python scripts/gui.py --remote</code>
        `;
        return;
      }
      const urls = info.remote_urls || [];
      if (!urls.length) {
        body.innerHTML = `
          <p class="muted">远程模式已开启，但未探测到局域网 IP。请确认电脑已连接 Wi-Fi 或 Tailscale。</p>
          <p class="muted">当前访问令牌：<code class="mono">${escapeHtml(info.token)}</code></p>
        `;
        return;
      }
      const listHtml = urls
        .map(
          (url) => `
          <div class="pairing-box">
            <span class="pairing-url mono">${escapeHtml(url)}</span>
            <button class="secondary-btn sm" data-copy-text="${escapeHtml(url)}">复制</button>
          </div>
        `
        )
        .join("");
      body.innerHTML = `
        <p class="muted">在手机浏览器打开以下任意配对链接即可直接遥控，并可「添加到主屏幕」作为轻量 App 使用：</p>
        ${listHtml}
        <p class="muted">访问令牌：<code class="mono">${escapeHtml(info.token)}</code></p>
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
    } catch (err) {
      body.innerHTML = `<p class="muted">${escapeHtml(err.message)}</p>`;
    }
  }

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
        appendLogLine(JSON.parse(ev.data), true);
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

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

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

    $$(".seg-btn[data-profile]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const profile = btn.dataset.profile;
        try {
          const snap = await apiFetch("/api/schedule", {
            method: "PUT",
            body: JSON.stringify({ profile }),
          });
          renderState(snap);
          showToast(`已切换至「${snap.schedule_profile_label}」托管档位`);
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

    $("#btn-add-task").addEventListener("click", async () => {
      if (!state.scripts.length) {
        await loadScripts().catch(() => {});
      }
      renderDynamicTaskFields();
      openModal("modal-add-task");
    });

    $("#new-task-type").addEventListener("change", renderDynamicTaskFields);

    $("#btn-confirm-add-task").addEventListener("click", async () => {
      try {
        const payload = collectTaskPayload();
        const snap = await apiFetch("/api/queue/tasks", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        renderState(snap);
        closeModal("modal-add-task");
        showToast("已加入执行队列");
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

    $("#btn-new-script").addEventListener("click", () => {
      state.isNewScript = true;
      state.selectedScript = null;
      $("#script-name-input").value = "";
      $("#script-name-input").readOnly = false;
      $("#script-code-input").value = state.defaultTemplate || "";
      $("#script-code-input").readOnly = false;
      $("#btn-save-script").disabled = false;
      $("#btn-delete-script").disabled = true;
      renderScriptsList();
      scheduleLiveValidate(true);
      $("#script-name-input").focus();
    });

    $("#script-code-input").addEventListener("input", () => {
      scheduleLiveValidate(false);
    });

    $("#btn-save-script").addEventListener("click", async () => {
      const name = $("#script-name-input").value.trim();
      if (!name) {
        showToast("请先输入脚本名称");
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
        setHint("脚本已保存。", "ok");
        showToast(`已保存脚本「${name}」`);
      } catch (err) {
        setHint(`保存失败：${err.message}`, "err");
      }
    });

    $("#btn-delete-script").addEventListener("click", async () => {
      const name = state.selectedScript;
      if (!name) return;
      try {
        await apiFetch(`/api/scripts/${encodeURIComponent(name)}`, {
          method: "DELETE",
        });
        state.selectedScript = null;
        await loadScripts();
        showToast(`已删除脚本「${name}」`);
      } catch (err) {
        showToast(err.message);
      }
    });

    $("#log-level-select").addEventListener("change", loadLogs);
    $("#btn-clear-logs").addEventListener("click", () => {
      $("#logs-container").innerHTML = "";
    });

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
  }

  async function bootstrap() {
    initToken();
    initTheme();
    bindEvents();
    try {
      const snap = await apiFetch("/api/state");
      renderState(snap);
      connectSSE();
    } catch {
      // 401 时已自动弹出配对验证框
    }
  }

  bootstrap();
})();
