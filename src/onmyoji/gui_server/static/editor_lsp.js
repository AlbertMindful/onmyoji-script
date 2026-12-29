/**
 * Shiranui Mini-LSP 悬浮提示、诊断跳转、智能补全与实时校验模块。
 */
(() => {
  function create(ctx) {
    const {
      $,
      apiFetch,
      ensureCursorVisible,
      escapeHtml,
      getCursorRowCol,
      state,
      syncCodeEditorVisuals,
      syncCodeScroll,
    } = ctx;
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


    return {
      measureTextWidth, getRowColFromPointer, lookupHoverAt, hideHoverCard, makeHoverKey, showHoverCard, showHoverAtCursor, jumpToFirstDiagnostic, hideCompletions, renderCompletionPopup, acceptCompletion, requestCompletions, setHint, scheduleLiveValidate,
    };
  }

  window.ShiranuiEditorLSP = { create };
})();
