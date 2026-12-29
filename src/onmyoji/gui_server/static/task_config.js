/**
 * Shiranui 任务参数配置弹层模块（由 app.js 注入共享上下文）。
 */
(() => {
  function create(ctx) {
    const {
      $,
      DEFAULT_AWAKENING_STAGES,
      DEFAULT_SOUL_DUNGEONS,
      ICONS,
      TASK_BY_TYPE,
      escapeHtml,
      openModal,
      state,
    } = ctx;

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

    return {
      collectTaskConfig, openTaskConfigModal
    };
  }

  window.ShiranuiTaskConfig = { create };
})();
