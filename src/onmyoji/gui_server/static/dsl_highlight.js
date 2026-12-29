/**
 * Shiranui .oas 实时语法高亮引擎（纯函数模块，供 app.js 调用）。
 */
(() => {
  function escapeHtml(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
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

  window.ShiranuiHighlight = {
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
  };
})();
