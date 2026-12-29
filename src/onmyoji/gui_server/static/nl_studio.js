/**
 * Shiranui 自然语言任务工作台模块（由 app.js 注入共享上下文）。
 */
(() => {
  function init(ctx) {
    const {
      $,
      $$,
      addTaskToQueue,
      apiFetch,
      escapeHtml,
      loadScripts,
      showToast,
      state,
      switchView,
    } = ctx;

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
            : "没听懂你的意思呢，要不要换个说法试试？";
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
  }

  window.ShiranuiNL = { init };
})();
