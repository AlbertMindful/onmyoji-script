(() => {
  "use strict";

  const INDENT_WIDTH = 4;
  const INSERT_J_TIMEOUT_MS = 450;
  const MAX_HISTORY = 200;

  function isWordChar(ch) {
    return !!ch && /[A-Za-z0-9_]/.test(ch);
  }

  function isSpace(ch) {
    return !!ch && /\s/.test(ch);
  }

  function getLines(text) {
    return text.split("\n");
  }

  function posToRowCol(text, pos) {
    const clamped = Math.max(0, Math.min(pos, text.length));
    const before = text.slice(0, clamped);
    const lines = before.split("\n");
    return { row: lines.length - 1, col: lines[lines.length - 1].length };
  }

  function rowColToPos(lines, row, col) {
    const r = Math.max(0, Math.min(row, lines.length - 1));
    let pos = 0;
    for (let i = 0; i < r; i++) {
      pos += lines[i].length + 1;
    }
    const c = Math.max(0, Math.min(col, lines[r].length));
    return pos + c;
  }

  function cmpLoc(a, b) {
    if (a.row !== b.row) return a.row - b.row;
    return a.col - b.col;
  }

  function sortLocs(a, b) {
    return cmpLoc(a, b) <= 0 ? [a, b] : [b, a];
  }

  function clampLoc(lines, row, col, insertMode = false) {
    const r = Math.max(0, Math.min(row, lines.length - 1));
    const len = lines[r].length;
    const maxCol = insertMode ? len : Math.max(0, len - 1);
    const c = Math.max(0, Math.min(col, maxCol));
    return { row: r, col: c };
  }

  function leadingSpaces(line) {
    const m = line.match(/^\s*/);
    return m ? m[0] : "";
  }

  function indentAfterLine(line) {
    const base = leadingSpaces(line);
    const codePart = line.split("#")[0].trimEnd();
    return codePart.endsWith(":") ? base + " ".repeat(INDENT_WIDTH) : base;
  }

  function wordForward(lines, row, col) {
    const line = lines[row];
    const n = line.length;
    let i = col;
    if (i < n && isWordChar(line[i])) {
      while (i < n && isWordChar(line[i])) i++;
    } else if (i < n && !isSpace(line[i])) {
      while (i < n && !isSpace(line[i]) && !isWordChar(line[i])) i++;
    }
    while (i < n && isSpace(line[i])) i++;
    if (i < n) return { row, col: i };
    if (row + 1 < lines.length) {
      const next = lines[row + 1];
      let j = 0;
      while (j < next.length && isSpace(next[j])) j++;
      return { row: row + 1, col: Math.min(j, Math.max(0, next.length - 1)) };
    }
    return { row, col: Math.max(0, n - 1) };
  }

  function wordBackward(lines, row, col) {
    let r = row;
    let c = col;
    if (c === 0) {
      if (r === 0) return { row: 0, col: 0 };
      r -= 1;
      c = lines[r].length;
    }
    const line = lines[r];
    let i = Math.min(c - 1, line.length - 1);
    while (i > 0 && isSpace(line[i])) i--;
    if (i >= 0 && isWordChar(line[i])) {
      while (i > 0 && isWordChar(line[i - 1])) i--;
    } else if (i >= 0 && !isSpace(line[i])) {
      while (i > 0 && !isSpace(line[i - 1]) && !isWordChar(line[i - 1])) i--;
    }
    return { row: r, col: Math.max(0, i) };
  }

  function wordEnd(lines, row, col) {
    const line = lines[row];
    const n = line.length;
    let i = Math.min(col + 1, Math.max(0, n - 1));
    while (i < n && isSpace(line[i])) i++;
    if (i < n && isWordChar(line[i])) {
      while (i + 1 < n && isWordChar(line[i + 1])) i++;
    } else if (i < n) {
      while (i + 1 < n && !isSpace(line[i + 1]) && !isWordChar(line[i + 1])) i++;
    }
    return { row, col: Math.min(i, Math.max(0, n - 1)) };
  }

  function wordEndBackward(lines, row, col, big = false) {
    let r = row;
    let c = col - 1;
    while (r >= 0) {
      const line = lines[r];
      if (c < 0) {
        r -= 1;
        if (r >= 0) c = lines[r].length - 1;
        continue;
      }
      if (big) {
        if (c < line.length && !isSpace(line[c])) {
          if (r === row && col < line.length && !isSpace(line[col])) {
            while (c >= 0 && !isSpace(line[c])) c--;
          } else {
            return { row: r, col: c };
          }
        }
        while (c >= 0 && isSpace(line[c])) c--;
        if (c >= 0) return { row: r, col: c };
      } else {
        if (r === row && col < line.length && !isSpace(line[col])) {
          if (isWordChar(line[col])) {
            while (c >= 0 && isWordChar(line[c])) c--;
          } else {
            while (c >= 0 && !isSpace(line[c]) && !isWordChar(line[c])) c--;
          }
        }
        while (c >= 0 && isSpace(line[c])) c--;
        if (c >= 0) return { row: r, col: c };
      }
      r -= 1;
      if (r >= 0) c = lines[r].length - 1;
    }
    return { row: 0, col: 0 };
  }

  function bigWordForward(lines, row, col) {
    const line = lines[row];
    const n = line.length;
    let i = col;
    while (i < n && !isSpace(line[i])) i++;
    while (i < n && isSpace(line[i])) i++;
    if (i < n) return { row, col: i };
    if (row + 1 < lines.length) {
      const next = lines[row + 1];
      let j = 0;
      while (j < next.length && isSpace(next[j])) j++;
      return { row: row + 1, col: Math.min(j, Math.max(0, next.length - 1)) };
    }
    return { row, col: Math.max(0, n - 1) };
  }

  function bigWordBackward(lines, row, col) {
    let r = row;
    let c = col;
    if (c === 0) {
      if (r === 0) return { row: 0, col: 0 };
      r -= 1;
      c = lines[r].length;
    }
    const line = lines[r];
    let i = Math.min(c - 1, line.length - 1);
    while (i > 0 && isSpace(line[i])) i--;
    while (i > 0 && !isSpace(line[i - 1])) i--;
    return { row: r, col: Math.max(0, i) };
  }

  function bigWordEnd(lines, row, col) {
    const line = lines[row];
    const n = line.length;
    let i = Math.min(col + 1, Math.max(0, n - 1));
    while (i < n && isSpace(line[i])) i++;
    while (i + 1 < n && !isSpace(line[i + 1])) i++;
    return { row, col: Math.min(i, Math.max(0, n - 1)) };
  }

  function paragraphForward(lines, row) {
    let r = row + 1;
    while (r < lines.length && !lines[r].trim()) r++;
    while (r < lines.length && lines[r].trim()) r++;
    return { row: Math.min(r, lines.length - 1), col: 0 };
  }

  function paragraphBackward(lines, row) {
    let r = row - 1;
    while (r > 0 && !lines[r].trim()) r--;
    while (r > 0 && lines[r].trim()) r--;
    return { row: Math.max(0, r), col: 0 };
  }

  function findCharOnLine(lines, row, col, cmd, targetChar, count = 1) {
    const line = lines[row];
    if (!line || !targetChar) return null;
    let pos = col;
    if (cmd === "f" || cmd === "t") {
      for (let k = 0; k < Math.max(1, count); k++) {
        const idx = line.indexOf(targetChar, pos + 1);
        if (idx === -1) return null;
        pos = idx;
      }
      return { row, col: cmd === "t" ? pos - 1 : pos };
    }
    if (cmd === "F" || cmd === "T") {
      for (let k = 0; k < Math.max(1, count); k++) {
        const idx = line.lastIndexOf(targetChar, pos - 1);
        if (idx === -1) return null;
        pos = idx;
      }
      return { row, col: cmd === "T" ? pos + 1 : pos };
    }
    return null;
  }

  function matchBracket(lines, row, col) {
    const line = lines[row];
    const pairs = { "(": ")", "[": "]", "{": "}" };
    const rev = { ")": "(", "]": "[", "}": "{" };
    let startCol = -1;
    for (let i = Math.min(col, line.length); i < line.length; i++) {
      if (pairs[line[i]] || rev[line[i]]) {
        startCol = i;
        break;
      }
    }
    if (startCol === -1) return null;
    const ch = line[startCol];
    if (pairs[ch]) {
      const target = pairs[ch];
      let depth = 0;
      for (let r = row; r < lines.length; r++) {
        const cur = lines[r];
        const cStart = r === row ? startCol : 0;
        for (let c = cStart; c < cur.length; c++) {
          if (cur[c] === ch) depth++;
          else if (cur[c] === target) {
            depth--;
            if (depth === 0) return { row: r, col: c };
          }
        }
      }
      return null;
    }
    const target = rev[ch];
    let depth = 0;
    for (let r = row; r >= 0; r--) {
      const cur = lines[r];
      const cStart = r === row ? startCol : cur.length - 1;
      for (let c = cStart; c >= 0; c--) {
        if (cur[c] === ch) depth++;
        else if (cur[c] === target) {
          depth--;
          if (depth === 0) return { row: r, col: c };
        }
      }
    }
    return null;
  }

  function extractWordAt(line, col) {
    if (!line) return "";
    let c = Math.min(col, line.length - 1);
    while (c < line.length && !isWordChar(line[c])) c++;
    if (c >= line.length) return "";
    let s = c;
    let e = c + 1;
    while (s > 0 && isWordChar(line[s - 1])) s--;
    while (e < line.length && isWordChar(line[e])) e++;
    return line.slice(s, e);
  }

  function splitPending(pending) {
    let i = 0;
    while (i < pending.length && /\d/.test(pending[i])) i++;
    const preDigits = pending.slice(0, i);
    const rest = pending.slice(i);
    if (!rest) return [preDigits, "", ""];
    return [preDigits, rest[0], rest.slice(1)];
  }

  class VimController {
    constructor(textarea, callbacks = {}) {
      this.ta = textarea;
      this.cb = callbacks;
      this.enabled = callbacks.enabled ?? true;
      this.mode = this.enabled ? "NORMAL" : "INSERT";
      this.pending = "";
      this.register = "";
      this.registerLinewise = false;
      this._lastClipboardSync = null;
      this.lastFind = null;
      this.lastEdit = null;
      this._insertSession = null;
      this.visualAnchor = null;
      this.visualHead = null;
      this.visualLinewise = false;
      this.insertJTime = 0;
      this.insertJPos = -1;
      this.undoStack = [];
      this.redoStack = [];
      this._notifyMode();
    }

    resetBuffer() {
      this.pending = "";
      this.visualAnchor = null;
      this.visualHead = null;
      this.visualLinewise = false;
      this._insertSession = null;
      this._clearInsertJ();
      this.undoStack = [];
      this.redoStack = [];
      this.mode = this.enabled ? "NORMAL" : "INSERT";
      this._notifyMode();
    }

    setEnabled(enabled) {
      this.enabled = Boolean(enabled);
      this.pending = "";
      this.visualAnchor = null;
      this.visualHead = null;
      this.visualLinewise = false;
      this._insertSession = null;
      this._clearInsertJ();
      this.mode = this.enabled ? "NORMAL" : "INSERT";
      if (this.mode === "NORMAL") {
        const lines = getLines(this.ta.value);
        const loc = this._cursorLoc();
        this._setCursor(clampLoc(lines, loc.row, loc.col, false));
      }
      this._notifyMode();
    }

    setMode(mode) {
      const prev = this.mode;
      if (prev === "INSERT" && mode !== "INSERT" && this._insertSession) {
        const sess = this._insertSession;
        this._insertSession = null;
        const curPos = this.ta.selectionStart || 0;
        const inserted =
          curPos >= sess.startPos ? this.ta.value.slice(sess.startPos, curPos) : "";
        if (sess.spec) {
          this.lastEdit = { ...sess.spec, insertedText: inserted };
        }
      }
      this.mode = mode;
      this.pending = "";
      this._clearInsertJ();
      if (mode === "INSERT" && prev !== "INSERT") {
        this._pushUndo();
      }
      if (mode !== "VISUAL") {
        this.visualAnchor = null;
        this.visualHead = null;
        this.visualLinewise = false;
      }
      this._notifyMode();
      if (prev === "INSERT" && mode === "NORMAL") {
        this.cb.onValidate?.(true);
      }
    }

    _beginInsertSession(spec) {
      this._insertSession = {
        spec,
        startPos: this.ta.selectionStart || 0,
      };
    }

    _notifyMode() {
      this.cb.onModeChange?.({
        enabled: this.enabled,
        mode: this.mode,
        pending: this.pending,
        visualLinewise: this.visualLinewise,
      });
    }

    _clearInsertJ() {
      this.insertJTime = 0;
      this.insertJPos = -1;
    }

    pushUndo() {
      this._pushUndo();
    }

    _pushUndo() {
      const snap = {
        value: this.ta.value,
        pos: this.ta.selectionStart || 0,
      };
      const top = this.undoStack[this.undoStack.length - 1];
      if (top && top.value === snap.value) return;
      this.undoStack.push(snap);
      if (this.undoStack.length > MAX_HISTORY) this.undoStack.shift();
      this.redoStack = [];
    }

    undo(count = 1) {
      for (let i = 0; i < count; i++) {
        if (!this.undoStack.length) break;
        const cur = { value: this.ta.value, pos: this.ta.selectionStart || 0 };
        const prev = this.undoStack.pop();
        if (prev.value === cur.value) {
          if (!this.undoStack.length) break;
          continue;
        }
        this.redoStack.push(cur);
        this.ta.value = prev.value;
        const lines = getLines(this.ta.value);
        const loc = posToRowCol(this.ta.value, prev.pos);
        this._setCursor(clampLoc(lines, loc.row, loc.col, !this.enabled));
        this._emitChange();
      }
    }

    redo(count = 1) {
      for (let i = 0; i < count; i++) {
        if (!this.redoStack.length) break;
        const cur = { value: this.ta.value, pos: this.ta.selectionStart || 0 };
        const next = this.redoStack.pop();
        this.undoStack.push(cur);
        this.ta.value = next.value;
        const lines = getLines(this.ta.value);
        const loc = posToRowCol(this.ta.value, next.pos);
        this._setCursor(clampLoc(lines, loc.row, loc.col, !this.enabled));
        this._emitChange();
      }
    }

    _cursorLoc() {
      return posToRowCol(this.ta.value, this.ta.selectionStart || 0);
    }

    _setCursor(loc) {
      const lines = getLines(this.ta.value);
      const pos = rowColToPos(lines, loc.row, loc.col);
      this.ta.setSelectionRange(pos, pos);
      this.cb.onCursorMove?.();
    }

    jumpToLine(lineNumber) {
      const lines = getLines(this.ta.value);
      const row = Math.max(0, Math.min(lines.length - 1, (Number(lineNumber) || 1) - 1));
      const line = lines[row] || "";
      const first = line.length - line.trimStart().length;
      const col = Math.min(first, Math.max(0, line.length - 1));
      this._setCursor({ row, col });
      this.cb.onCenterCursor?.();
    }

    _visibleLineRange() {
      const style = getComputedStyle(this.ta);
      const padTop = parseFloat(style.paddingTop) || 6;
      const fontSize = parseFloat(style.fontSize) || 13;
      const computedLh = parseFloat(style.lineHeight);
      const lh = Number.isFinite(computedLh) ? computedLh : fontSize * 1.65;
      const total = getLines(this.ta.value).length;
      const first = Math.max(0, Math.floor(Math.max(0, this.ta.scrollTop - padTop) / lh));
      const visibleCount = Math.max(1, Math.floor(this.ta.clientHeight / lh));
      const last = Math.min(total - 1, first + visibleCount - 1);
      return { first, last, visibleCount };
    }

    _updateVisualSelection() {
      if (!this.visualAnchor || !this.visualHead) return;
      const lines = getLines(this.ta.value);
      const [start, end] = sortLocs(this.visualAnchor, this.visualHead);
      if (this.visualLinewise) {
        const sPos = rowColToPos(lines, start.row, 0);
        const ePos = rowColToPos(lines, end.row, lines[end.row].length);
        this.ta.setSelectionRange(sPos, ePos);
      } else {
        const sPos = rowColToPos(lines, start.row, start.col);
        const eCol = Math.min(end.col + 1, lines[end.row].length);
        const ePos = rowColToPos(lines, end.row, eCol);
        this.ta.setSelectionRange(sPos, ePos);
      }
      this.cb.onCursorMove?.();
    }

    _moveTo(row, col, insertMode = false) {
      const lines = getLines(this.ta.value);
      const target = clampLoc(lines, row, col, insertMode);
      if (this.mode === "VISUAL" && this.visualAnchor) {
        this.visualHead = target;
        this._updateVisualSelection();
      } else {
        this._setCursor(target);
      }
    }

    _replaceRange(text, start, end, recordUndo = true) {
      if (recordUndo) this._pushUndo();
      const lines = getLines(this.ta.value);
      const sPos = rowColToPos(lines, start.row, start.col);
      const ePos = rowColToPos(lines, end.row, end.col);
      this.ta.value = this.ta.value.slice(0, sPos) + text + this.ta.value.slice(ePos);
      this._emitChange();
    }

    _emitChange() {
      this.cb.onChange?.();
    }

    _setRegister(text, linewise = false) {
      const norm = String(text ?? "");
      this.register = norm;
      this.registerLinewise = Boolean(linewise);
      const clipVal = this.registerLinewise ? norm + "\n" : norm;
      this._lastClipboardSync = clipVal;
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(clipVal).catch(() => {});
      }
    }

    _extractText(lines, start, end) {
      const sPos = rowColToPos(lines, start.row, start.col);
      const ePos = rowColToPos(lines, end.row, end.col);
      return this.ta.value.slice(sPos, ePos);
    }

    _deleteLines(startRow, endRow) {
      const lines = getLines(this.ta.value);
      const sr = Math.max(0, Math.min(startRow, lines.length - 1));
      const er = Math.max(sr, Math.min(endRow, lines.length - 1));
      this._setRegister(lines.slice(sr, er + 1).join("\n"), true);
      if (sr === 0 && er === lines.length - 1) {
        this._replaceRange("", { row: 0, col: 0 }, { row: er, col: lines[er].length });
        this._setCursor({ row: 0, col: 0 });
      } else if (er === lines.length - 1) {
        this._replaceRange(
          "",
          { row: sr - 1, col: lines[sr - 1].length },
          { row: er, col: lines[er].length }
        );
        this._setCursor({ row: sr - 1, col: 0 });
      } else {
        this._replaceRange("", { row: sr, col: 0 }, { row: er + 1, col: 0 });
        this._setCursor({ row: sr, col: 0 });
      }
    }

    _indentLines(startRow, endRow, delta) {
      const lines = getLines(this.ta.value);
      if (!lines.length || delta === 0) return;
      const sr = Math.max(0, Math.min(startRow, lines.length - 1));
      const er = Math.max(sr, Math.min(endRow, lines.length - 1));
      const slice = lines.slice(sr, er + 1);
      const next = slice.map((line) => {
        if (delta > 0) {
          return line.trim() ? " ".repeat(INDENT_WIDTH * delta) + line : "";
        }
        const toRemove = INDENT_WIDTH * -delta;
        let idx = 0;
        let removed = 0;
        while (idx < line.length && removed < toRemove) {
          if (line[idx] === " ") {
            idx++;
            removed++;
          } else if (line[idx] === "\t") {
            idx++;
            removed += INDENT_WIDTH;
          } else {
            break;
          }
        }
        return line.slice(idx);
      });
      if (next.join("\n") !== slice.join("\n")) {
        this._replaceRange(
          next.join("\n"),
          { row: sr, col: 0 },
          { row: er, col: lines[er].length }
        );
      }
      const firstLine = next[0];
      const firstNonBlank = firstLine.length - firstLine.trimStart().length;
      this._moveTo(sr, Math.min(firstNonBlank, Math.max(0, firstLine.length - 1)));
    }

    toggleCommentLines(startRow, endRow) {
      const lines = getLines(this.ta.value);
      if (!lines.length) return;
      const sr = Math.max(0, Math.min(startRow, lines.length - 1));
      const er = Math.max(sr, Math.min(endRow, lines.length - 1));
      const slice = lines.slice(sr, er + 1);
      const nonEmpty = slice.filter((l) => l.trim().length > 0);
      const allCommented = nonEmpty.length > 0 && nonEmpty.every((l) => /^\s*#/.test(l));

      let minIndent = Infinity;
      for (const l of nonEmpty) {
        const ind = l.length - l.trimStart().length;
        if (ind < minIndent) minIndent = ind;
      }
      if (!Number.isFinite(minIndent)) minIndent = 0;

      const next = slice.map((line) => {
        if (!line.trim()) return line;
        if (allCommented) {
          return line.replace(/^(\s*)#\s?/, "$1");
        }
        return line.slice(0, minIndent) + "# " + line.slice(minIndent);
      });

      if (next.join("\n") !== slice.join("\n")) {
        this._replaceRange(
          next.join("\n"),
          { row: sr, col: 0 },
          { row: er, col: lines[er].length }
        );
      }
      const firstLine = next[0];
      const firstNonBlank = firstLine.length - firstLine.trimStart().length;
      this._setCursor({ row: sr, col: Math.min(firstNonBlank, Math.max(0, firstLine.length - 1)) });
    }

    _adjustNumber(delta) {
      const lines = getLines(this.ta.value);
      const { row, col } = this._cursorLoc();
      const line = lines[row] || "";
      const numRe = /-?\d+/g;
      let match = null;
      let m;
      while ((m = numRe.exec(line)) !== null) {
        const s = m.index;
        const e = s + m[0].length;
        if (e > col) {
          match = { s, e, raw: m[0] };
          break;
        }
      }
      if (!match) return false;
      const nextVal = String(parseInt(match.raw, 10) + delta);
      this._replaceRange(nextVal, { row, col: match.s }, { row, col: match.e });
      this._moveTo(row, match.s + nextVal.length - 1);
      return true;
    }

    _transformCaseRange(start, end, mode) {
      const lines = getLines(this.ta.value);
      const [s, e] = sortLocs(start, end);
      if (cmpLoc(s, e) === 0) return;
      const selected = this._extractText(lines, s, e);
      const next = mode === "lower" ? selected.toLowerCase() : selected.toUpperCase();
      if (next !== selected) {
        this._replaceRange(next, s, e);
      }
      this._moveTo(s.row, s.col);
    }

    _applyOperator(op, start, end, linewise = false, editSpec = null) {
      const lines = getLines(this.ta.value);
      if (linewise) {
        const sr = Math.max(0, Math.min(Math.min(start.row, end.row), lines.length - 1));
        const er = Math.max(sr, Math.min(Math.max(start.row, end.row), lines.length - 1));
        if (op === ">") {
          this._indentLines(sr, er, 1);
          if (editSpec) this.lastEdit = editSpec;
          return;
        }
        if (op === "<") {
          this._indentLines(sr, er, -1);
          if (editSpec) this.lastEdit = editSpec;
          return;
        }
        if (op === "gu" || op === "gU") {
          this._transformCaseRange(
            { row: sr, col: 0 },
            { row: er, col: lines[er].length },
            op === "gu" ? "lower" : "upper"
          );
          if (editSpec) this.lastEdit = editSpec;
          return;
        }
        if (op === "y") {
          this._setRegister(lines.slice(sr, er + 1).join("\n"), true);
          return;
        }
        if (op === "d") {
          this._deleteLines(sr, er);
          if (editSpec) this.lastEdit = editSpec;
          return;
        }
        if (op === "c") {
          const indent = leadingSpaces(lines[sr]);
          this._setRegister(lines.slice(sr, er + 1).join("\n"), true);
          this._replaceRange(indent, { row: sr, col: 0 }, { row: er, col: lines[er].length });
          this._setCursor({ row: sr, col: indent.length });
          this.setMode("INSERT");
          if (editSpec) this._beginInsertSession(editSpec);
          return;
        }
        return;
      }

      if (op === ">" || op === "<") {
        const sr = Math.min(start.row, end.row);
        const er = Math.max(start.row, end.row);
        this._indentLines(sr, er, op === ">" ? 1 : -1);
        if (editSpec) this.lastEdit = editSpec;
        return;
      }

      if (op === "gu" || op === "gU") {
        this._transformCaseRange(start, end, op === "gu" ? "lower" : "upper");
        if (editSpec) this.lastEdit = editSpec;
        return;
      }

      const [s, e] = sortLocs(start, end);
      if (cmpLoc(s, e) === 0) {
        if (op === "c") {
          this.setMode("INSERT");
          if (editSpec) this._beginInsertSession(editSpec);
        }
        return;
      }

      this._setRegister(this._extractText(lines, s, e), false);
      if (op === "y") {
        this._moveTo(s.row, s.col);
        return;
      }
      this._replaceRange("", s, e);
      if (op === "c") {
        this.setMode("INSERT");
        const nextLines = getLines(this.ta.value);
        this._setCursor(clampLoc(nextLines, s.row, s.col, true));
        if (editSpec) this._beginInsertSession(editSpec);
      } else {
        this._moveTo(s.row, s.col);
        if (editSpec) this.lastEdit = editSpec;
      }
    }

    _repeatLastEdit(overrideCount = null) {
      const edit = this.lastEdit;
      if (!edit) return;
      const count = overrideCount ?? edit.count ?? 1;
      const lines = getLines(this.ta.value);
      const { row, col } = this._cursorLoc();
      const line = lines[row] || "";

      if (edit.type === "opLine") {
        const endRow = Math.min(row + count - 1, lines.length - 1);
        this._applyOperator(edit.op, { row, col: 0 }, { row: endRow, col: 0 }, true);
        if (edit.op === "c" && edit.insertedText) {
          this._insertTextAtCursor(edit.insertedText);
          this.setMode("NORMAL");
          const loc = this._cursorLoc();
          this._moveTo(loc.row, Math.max(0, loc.col - 1));
        }
        return;
      }
      if (edit.type === "opObj") {
        const obj = this._resolveTextObject(lines, row, col, edit.objChar, edit.inner);
        if (obj) {
          this._applyOperator(edit.op, obj[0], obj[1], false);
          if (edit.op === "c" && edit.insertedText) {
            this._insertTextAtCursor(edit.insertedText);
            this.setMode("NORMAL");
            const loc = this._cursorLoc();
            this._moveTo(loc.row, Math.max(0, loc.col - 1));
          }
        }
        return;
      }
      if (edit.type === "opMotion") {
        const resolved = this._resolveOperatorMotion(lines, edit.op, edit.motion, row, col, count);
        if (resolved) {
          this._applyOperator(edit.op, resolved[0], resolved[1], resolved[2]);
          if (edit.op === "c" && edit.insertedText) {
            this._insertTextAtCursor(edit.insertedText);
            this.setMode("NORMAL");
            const loc = this._cursorLoc();
            this._moveTo(loc.row, Math.max(0, loc.col - 1));
          }
        }
        return;
      }
      if (edit.type === "comment") {
        const endRow = Math.min(row + count - 1, lines.length - 1);
        this.toggleCommentLines(row, endRow);
        return;
      }
      if (edit.type === "replaceChar") {
        if (col < line.length) {
          const endCol = Math.min(line.length, col + count);
          this._replaceRange(edit.ch.repeat(endCol - col), { row, col }, { row, col: endCol });
          this._moveTo(row, Math.max(col, endCol - 1));
        }
        return;
      }
      if (edit.type === "x") {
        if (col < line.length) {
          const endCol = Math.min(line.length, col + count);
          this._setRegister(line.slice(col, endCol), false);
          this._replaceRange("", { row, col }, { row, col: endCol });
          this._moveTo(row, col);
        }
        return;
      }
      if (edit.type === "X") {
        if (col > 0) {
          const startCol = Math.max(0, col - count);
          this._setRegister(line.slice(startCol, col), false);
          this._replaceRange("", { row, col: startCol }, { row, col });
          this._moveTo(row, startCol);
        }
        return;
      }
      if (edit.type === "D") {
        this._setRegister(line.slice(col), false);
        this._replaceRange("", { row, col }, { row, col: line.length });
        this._moveTo(row, Math.max(0, col - 1));
        return;
      }
      if (edit.type === "tilde") {
        if (col < line.length) {
          const endCol = Math.min(line.length, col + count);
          const swapped = line
            .slice(col, endCol)
            .split("")
            .map((c) => (c === c.toUpperCase() ? c.toLowerCase() : c.toUpperCase()))
            .join("");
          this._replaceRange(swapped, { row, col }, { row, col: endCol });
          this._moveTo(row, Math.min(endCol, Math.max(0, line.length - 1)));
        }
        return;
      }
      if (edit.type === "adjustNum") {
        this._adjustNumber(edit.sign * count);
        return;
      }
      if (edit.type === "J") {
        this._joinLines(count);
        return;
      }
      if (edit.type === "paste") {
        this._paste(edit.after, count);
        return;
      }
      if (edit.type === "insert" && edit.insertedText) {
        const text = edit.insertedText;
        this._pushUndo();
        if (edit.cmd === "o") {
          const indent = indentAfterLine(line);
          this._replaceRange("\n" + indent + text, { row, col: line.length }, { row, col: line.length }, false);
          this._moveTo(row + 1, Math.max(0, indent.length + text.length - 1));
        } else if (edit.cmd === "O") {
          const indent = leadingSpaces(line);
          this._replaceRange(indent + text + "\n", { row, col: 0 }, { row, col: 0 }, false);
          this._moveTo(row, Math.max(0, indent.length + text.length - 1));
        } else if (edit.cmd === "A") {
          this._replaceRange(text, { row, col: line.length }, { row, col: line.length }, false);
          this._moveTo(row, Math.max(0, line.length + text.length - 1));
        } else if (edit.cmd === "I") {
          const first = line.length - line.trimStart().length;
          this._replaceRange(text, { row, col: first }, { row, col: first }, false);
          this._moveTo(row, Math.max(0, first + text.length - 1));
        } else if (edit.cmd === "a") {
          const insCol = Math.min(col + 1, line.length);
          this._replaceRange(text, { row, col: insCol }, { row, col: insCol }, false);
          this._moveTo(row, Math.max(0, insCol + text.length - 1));
        } else if (edit.cmd === "C") {
          this._replaceRange(text, { row, col }, { row, col: line.length }, false);
          this._moveTo(row, Math.max(0, col + text.length - 1));
        } else if (edit.cmd === "s") {
          const endCol = Math.min(line.length, col + count);
          this._replaceRange(text, { row, col }, { row, col: endCol }, false);
          this._moveTo(row, Math.max(0, col + text.length - 1));
        } else {
          this._replaceRange(text, { row, col }, { row, col }, false);
          this._moveTo(row, Math.max(0, col + text.length - 1));
        }
      }
    }

    _insertTextAtCursor(text) {
      const pos = this.ta.selectionStart || 0;
      this.ta.value = this.ta.value.slice(0, pos) + text + this.ta.value.slice(pos);
      this.ta.setSelectionRange(pos + text.length, pos + text.length);
      this._emitChange();
    }

    _joinLines(count = 1) {
      this._pushUndo();
      for (let k = 0; k < count; k++) {
        const curLines = getLines(this.ta.value);
        const curR = this._cursorLoc().row;
        if (curR + 1 >= curLines.length) break;
        const curLine = curLines[curR];
        const nextTrimmed = curLines[curR + 1].trimStart();
        const sep = curLine && nextTrimmed ? " " : "";
        this._replaceRange(
          sep + nextTrimmed,
          { row: curR, col: curLine.length },
          { row: curR + 1, col: curLines[curR + 1].length },
          false
        );
      }
    }

    async _resolvePastePayload() {
      if (navigator.clipboard?.readText) {
        try {
          const clip = await navigator.clipboard.readText();
          if (typeof clip === "string" && clip.length > 0) {
            const norm = clip.replace(/\r\n/g, "\n");
            if (norm === this._lastClipboardSync && this.register) {
              return { text: this.register, linewise: this.registerLinewise };
            }
            const linewise = norm.endsWith("\n");
            const text = linewise ? norm.slice(0, -1) : norm;
            if (text.length > 0) {
              this.register = text;
              this.registerLinewise = linewise;
              this._lastClipboardSync = norm;
              return { text, linewise };
            }
          }
        } catch {
          // 剪贴板不可读时回退到内部寄存器
        }
      }
      if (!this.register) return null;
      return { text: this.register, linewise: this.registerLinewise };
    }

    _pasteWithPayload(text, linewise, after = true, count = 1) {
      if (!text) return;
      this._pushUndo();
      if (this.ta.value.length === 0) {
        const repeated = Array.from({ length: count }, () => text).join(linewise ? "\n" : "");
        this._replaceRange(repeated, { row: 0, col: 0 }, { row: 0, col: 0 }, false);
        if (linewise) {
          this._moveTo(0, 0);
        } else {
          const endLoc = posToRowCol(this.ta.value, Math.max(0, repeated.length - 1));
          this._moveTo(endLoc.row, endLoc.col);
        }
        return;
      }
      for (let k = 0; k < count; k++) {
        const curLines = getLines(this.ta.value);
        const curLoc = this._cursorLoc();
        const curLine = curLines[curLoc.row];
        if (linewise) {
          if (after) {
            this._replaceRange(
              "\n" + text,
              { row: curLoc.row, col: curLine.length },
              { row: curLoc.row, col: curLine.length },
              false
            );
            this._moveTo(curLoc.row + 1, 0);
          } else {
            this._replaceRange(
              text + "\n",
              { row: curLoc.row, col: 0 },
              { row: curLoc.row, col: 0 },
              false
            );
            this._moveTo(curLoc.row, 0);
          }
        } else {
          const insCol = after ? Math.min(curLoc.col + 1, curLine.length) : curLoc.col;
          const insPos = rowColToPos(curLines, curLoc.row, insCol);
          this._replaceRange(
            text,
            { row: curLoc.row, col: insCol },
            { row: curLoc.row, col: insCol },
            false
          );
          const endLoc = posToRowCol(this.ta.value, Math.max(0, insPos + text.length - 1));
          this._moveTo(endLoc.row, endLoc.col);
        }
      }
    }

    _paste(after = true, count = 1) {
      this._resolvePastePayload().then((payload) => {
        if (!payload || !payload.text) return;
        this._pasteWithPayload(payload.text, payload.linewise, after, count);
      });
    }

    _pasteOverVisual(start, end, visualLinewise) {
      this._resolvePastePayload().then((payload) => {
        if (!payload || !payload.text) {
          this.setMode("NORMAL");
          return;
        }
        const curLines = getLines(this.ta.value);
        let replaced = "";
        if (visualLinewise) {
          const sr = Math.max(0, Math.min(start.row, curLines.length - 1));
          const er = Math.max(sr, Math.min(end.row, curLines.length - 1));
          replaced = curLines.slice(sr, er + 1).join("\n");
          this._replaceRange(payload.text, { row: sr, col: 0 }, { row: er, col: curLines[er].length });
          this.setMode("NORMAL");
          this._moveTo(sr, 0);
          this._setRegister(replaced, true);
        } else {
          replaced = this._extractText(curLines, start, end);
          const insPos = rowColToPos(curLines, start.row, start.col);
          this._replaceRange(payload.text, start, end);
          this.setMode("NORMAL");
          const endLoc = posToRowCol(this.ta.value, Math.max(0, insPos + payload.text.length - 1));
          this._moveTo(endLoc.row, endLoc.col);
          this._setRegister(replaced, false);
        }
      });
    }

    _resolveWordObject(lines, row, col, inner, big = false) {
      const line = lines[row];
      const n = line.length;
      if (!n) return null;
      const c = Math.min(col, n - 1);
      let start = c;
      let end = c + 1;

      if (big) {
        if (isSpace(line[c])) {
          while (start > 0 && isSpace(line[start - 1])) start--;
          while (end < n && isSpace(line[end])) end++;
        } else {
          while (start > 0 && !isSpace(line[start - 1])) start--;
          while (end < n && !isSpace(line[end])) end++;
        }
      } else if (isSpace(line[c])) {
        while (start > 0 && isSpace(line[start - 1])) start--;
        while (end < n && isSpace(line[end])) end++;
      } else if (isWordChar(line[c])) {
        while (start > 0 && isWordChar(line[start - 1])) start--;
        while (end < n && isWordChar(line[end])) end++;
      } else {
        while (start > 0 && !isSpace(line[start - 1]) && !isWordChar(line[start - 1])) start--;
        while (end < n && !isSpace(line[end]) && !isWordChar(line[end])) end++;
      }

      if (!inner) {
        if (!isSpace(line[c])) {
          let trailing = end;
          while (trailing < n && isSpace(line[trailing])) trailing++;
          if (trailing > end) end = trailing;
          else {
            while (start > 0 && isSpace(line[start - 1])) start--;
          }
        } else if (end < n) {
          if (big) {
            while (end < n && !isSpace(line[end])) end++;
          } else if (isWordChar(line[end])) {
            while (end < n && isWordChar(line[end])) end++;
          } else {
            while (end < n && !isSpace(line[end]) && !isWordChar(line[end])) end++;
          }
        }
      }
      return [
        { row, col: start },
        { row, col: end },
      ];
    }

    _resolveSentenceObject(lines, row, col, inner) {
      const line = lines[row];
      const n = line.length;
      if (!n) return null;
      const c = Math.min(col, n - 1);
      const closing = new Set(['"', "'", ")", "]", "}", "”", "’", "）", "》"]);
      const isEnd = (idx) => {
        const ch = line[idx];
        if ("。！？;；".includes(ch)) return true;
        if (".!?".includes(ch)) {
          let j = idx + 1;
          while (j < n && closing.has(line[j])) j++;
          return j >= n || isSpace(line[j]);
        }
        return false;
      };
      const spans = [];
      let segStart = 0;
      while (segStart < n && isSpace(line[segStart])) segStart++;
      let idx = segStart;
      while (idx < n) {
        if (isEnd(idx)) {
          let endExcl = idx + 1;
          while (endExcl < n && closing.has(line[endExcl])) endExcl++;
          spans.push([segStart, endExcl]);
          let nxt = endExcl;
          while (nxt < n && isSpace(line[nxt])) nxt++;
          segStart = nxt;
          idx = nxt;
        } else {
          idx++;
        }
      }
      if (segStart < n) {
        let endExcl = n;
        while (endExcl > segStart && isSpace(line[endExcl - 1])) endExcl--;
        if (endExcl > segStart) spans.push([segStart, endExcl]);
      }
      if (!spans.length) return [{ row, col: 0 }, { row, col: n }];
      let chosen = spans.length - 1;
      for (let i = 0; i < spans.length; i++) {
        const nextS = i + 1 < spans.length ? spans[i + 1][0] : n;
        if (c < nextS) {
          chosen = i;
          break;
        }
      }
      let [s, e] = spans[chosen];
      if (!inner) {
        let trailing = e;
        while (trailing < n && isSpace(line[trailing])) trailing++;
        if (trailing > e) e = trailing;
        else if (chosen > 0) {
          while (s > 0 && isSpace(line[s - 1])) s--;
        }
      }
      return [{ row, col: s }, { row, col: e }];
    }

    _resolveQuoteObject(lines, row, col, quote, inner) {
      const line = lines[row];
      const positions = [];
      for (let i = 0; i < line.length; i++) {
        if (line[i] === quote && (i === 0 || line[i - 1] !== "\\")) positions.push(i);
      }
      if (positions.length < 2) return null;
      const pairs = [];
      for (let i = 0; i < positions.length - 1; i += 2) {
        pairs.push([positions[i], positions[i + 1]]);
      }
      let chosen = pairs.find(([l, r]) => l <= col && col <= r);
      if (!chosen) chosen = pairs.find(([l]) => l > col);
      if (!chosen) return null;
      const [left, right] = chosen;
      return inner
        ? [{ row, col: left + 1 }, { row, col: right }]
        : [{ row, col: left }, { row, col: right + 1 }];
    }

    _resolvePairObject(lines, row, col, openCh, closeCh, inner) {
      let openLoc = null;
      let depth = 0;
      for (let r = row; r >= 0 && !openLoc; r--) {
        const cur = lines[r];
        const cStart = r === row ? Math.min(col, cur.length - 1) : cur.length - 1;
        for (let c = cStart; c >= 0; c--) {
          const ch = cur[c];
          if (ch === closeCh && !(r === row && c === col)) depth++;
          else if (ch === openCh) {
            if (depth === 0) {
              openLoc = { row: r, col: c };
              break;
            }
            depth--;
          }
        }
      }
      if (!openLoc) {
        const idx = lines[row].indexOf(openCh, col);
        if (idx === -1) return null;
        openLoc = { row, col: idx };
      }
      let closeLoc = null;
      depth = 0;
      for (let r = openLoc.row; r < lines.length && !closeLoc; r++) {
        const cur = lines[r];
        const cStart = r === openLoc.row ? openLoc.col : 0;
        for (let c = cStart; c < cur.length; c++) {
          if (cur[c] === openCh) depth++;
          else if (cur[c] === closeCh) {
            depth--;
            if (depth === 0) {
              closeLoc = { row: r, col: c };
              break;
            }
          }
        }
      }
      if (!closeLoc) return null;
      return inner
        ? [{ row: openLoc.row, col: openLoc.col + 1 }, closeLoc]
        : [openLoc, { row: closeLoc.row, col: closeLoc.col + 1 }];
    }

    _resolveTextObject(lines, row, col, objChar, inner) {
      if (objChar === "w") return this._resolveWordObject(lines, row, col, inner, false);
      if (objChar === "W") return this._resolveWordObject(lines, row, col, inner, true);
      if (objChar === "s") return this._resolveSentenceObject(lines, row, col, inner);
      if (objChar === '"' || objChar === "'" || objChar === "`") {
        return this._resolveQuoteObject(lines, row, col, objChar, inner);
      }
      if (objChar === "(" || objChar === ")" || objChar === "b") {
        return this._resolvePairObject(lines, row, col, "(", ")", inner);
      }
      if (objChar === "[" || objChar === "]") {
        return this._resolvePairObject(lines, row, col, "[", "]", inner);
      }
      if (objChar === "{" || objChar === "}" || objChar === "B") {
        return this._resolvePairObject(lines, row, col, "{", "}", inner);
      }
      return null;
    }

    _resolveMotionTarget(lines, ch, row, col, count = 1, hasExplicitCount = false) {
      if (ch === "h") return clampLoc(lines, row, col - count);
      if (ch === "l") return clampLoc(lines, row, col + count);
      if (ch === "j") return clampLoc(lines, row + count, col);
      if (ch === "k") return clampLoc(lines, row - count, col);
      if (ch === "0") return { row, col: 0 };
      if (ch === "^") {
        const line = lines[row];
        const first = line.length - line.trimStart().length;
        return { row, col: Math.min(first, Math.max(0, line.length - 1)) };
      }
      if (ch === "$") return { row, col: Math.max(0, lines[row].length - 1) };
      if (ch === "{" || ch === "}") {
        let loc = { row, col };
        const fn = ch === "{" ? paragraphBackward : paragraphForward;
        for (let i = 0; i < count; i++) loc = fn(lines, loc.row);
        return loc;
      }
      if (ch === "H" || ch === "M" || ch === "L") {
        const { first, last } = this._visibleLineRange();
        const r = ch === "H" ? first : ch === "L" ? last : Math.floor((first + last) / 2);
        const line = lines[r] || "";
        const firstNb = line.length - line.trimStart().length;
        return { row: r, col: Math.min(firstNb, Math.max(0, line.length - 1)) };
      }
      if (ch === "w" || ch === "b" || ch === "e" || ch === "W" || ch === "B" || ch === "E") {
        const fnMap = {
          w: wordForward,
          b: wordBackward,
          e: wordEnd,
          W: bigWordForward,
          B: bigWordBackward,
          E: bigWordEnd,
        };
        let loc = { row, col };
        for (let i = 0; i < count; i++) loc = fnMap[ch](lines, loc.row, loc.col);
        return loc;
      }
      if (ch === "G") {
        const targetRow = hasExplicitCount
          ? Math.max(0, Math.min(count - 1, lines.length - 1))
          : lines.length - 1;
        return { row: targetRow, col: 0 };
      }
      if (ch === "%") return matchBracket(lines, row, col);
      if ((ch === ";" || ch === ",") && this.lastFind) {
        let [lastCmd, lastTarget] = this.lastFind;
        if (ch === ",") {
          const flip = { f: "F", F: "f", t: "T", T: "t" };
          lastCmd = flip[lastCmd];
        }
        return findCharOnLine(lines, row, col, lastCmd, lastTarget, count);
      }
      return null;
    }

    _handleMotion(lines, ch, row, col, count = 1, hasExplicitCount = false) {
      const target = this._resolveMotionTarget(lines, ch, row, col, count, hasExplicitCount);
      if (!target) return false;
      this._moveTo(target.row, target.col);
      return true;
    }

    _resolveOperatorMotion(lines, op, motion, row, col, count) {
      const line = lines[row];
      if (motion === "j" || motion === "k" || motion === "G" || motion === "{" || motion === "}") {
        let endRow = row;
        if (motion === "j") endRow = Math.min(row + count, lines.length - 1);
        else if (motion === "k") endRow = Math.max(0, row - count);
        else if (motion === "G") endRow = lines.length - 1;
        else if (motion === "}") {
          let loc = { row, col: 0 };
          for (let i = 0; i < count; i++) loc = paragraphForward(lines, loc.row);
          endRow = loc.row;
        } else if (motion === "{") {
          let loc = { row, col: 0 };
          for (let i = 0; i < count; i++) loc = paragraphBackward(lines, loc.row);
          endRow = loc.row;
        }
        return [{ row, col: 0 }, { row: endRow, col: 0 }, true];
      }
      if (motion === "w" || motion === "W") {
        const fwd = motion === "w" ? wordForward : bigWordForward;
        const endFn = motion === "w" ? wordEnd : bigWordEnd;
        if (op === "c" && col < line.length && !isSpace(line[col])) {
          let loc = { row, col };
          for (let i = 0; i < count; i++) loc = endFn(lines, loc.row, loc.col);
          return [{ row, col }, { row: loc.row, col: Math.min(loc.col + 1, lines[loc.row].length) }, false];
        }
        let loc = { row, col };
        for (let step = 0; step < count; step++) {
          const nxt = fwd(lines, loc.row, loc.col);
          if (nxt.row > loc.row) {
            if (step === count - 1) return [{ row, col }, { row: loc.row, col: lines[loc.row].length }, false];
            loc = nxt;
          } else if (nxt.row === loc.row && nxt.col === loc.col) {
            return [{ row, col }, { row: loc.row, col: lines[loc.row].length }, false];
          } else {
            loc = nxt;
          }
        }
        return [{ row, col }, loc, false];
      }
      if (motion === "e" || motion === "E") {
        const fn = motion === "e" ? wordEnd : bigWordEnd;
        let loc = { row, col };
        for (let i = 0; i < count; i++) loc = fn(lines, loc.row, loc.col);
        return [{ row, col }, { row: loc.row, col: Math.min(loc.col + 1, lines[loc.row].length) }, false];
      }
      if (motion === "b" || motion === "B") {
        const fn = motion === "b" ? wordBackward : bigWordBackward;
        let loc = { row, col };
        for (let i = 0; i < count; i++) loc = fn(lines, loc.row, loc.col);
        return [loc, { row, col }, false];
      }
      if (motion === "$") return [{ row, col }, { row, col: line.length }, false];
      if (motion === "0") return [{ row, col: 0 }, { row, col }, false];
      if (motion === "^") {
        const first = line.length - line.trimStart().length;
        return [{ row, col: Math.min(first, col) }, { row, col: Math.max(first, col) }, false];
      }
      if (motion === "h") return [{ row, col: Math.max(0, col - count) }, { row, col }, false];
      if (motion === "l") return [{ row, col }, { row, col: Math.min(line.length, col + count) }, false];
      if (motion === "%") {
        const target = matchBracket(lines, row, col);
        if (!target) return null;
        if (cmpLoc(target, { row, col }) >= 0) {
          return [{ row, col }, { row: target.row, col: Math.min(target.col + 1, lines[target.row].length) }, false];
        }
        return [target, { row, col: Math.min(col + 1, line.length) }, false];
      }
      if ((motion === ";" || motion === ",") && this.lastFind) {
        let [lastCmd, lastTarget] = this.lastFind;
        if (motion === ",") {
          const flip = { f: "F", F: "f", t: "T", T: "t" };
          lastCmd = flip[lastCmd];
        }
        const target = findCharOnLine(lines, row, col, lastCmd, lastTarget, count);
        if (!target) return null;
        if (lastCmd === "f" || lastCmd === "t") {
          return [{ row, col }, { row, col: Math.min(target.col + 1, line.length) }, false];
        }
        return [target, { row, col }, false];
      }
      return null;
    }

    handleKeyDown(ev) {
      if (!this.enabled) return false;
      if (ev.isComposing || ev.keyCode === 229) return false;

      // 让保存 / 帮助文档 / Vim 开关 / 补全 / Cmd 快捷键走外层
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s") return false;
      if (ev.key === "F1" || ev.key === "F2") return false;
      if (ev.ctrlKey && ev.code === "Space") {
        if (this.mode !== "INSERT") this.setMode("INSERT");
        return false;
      }
      if (ev.metaKey) return false;

      if (this.mode === "INSERT") return this._handleInsertKey(ev);
      if (this.mode === "NORMAL") return this._handleNormalKey(ev);
      if (this.mode === "VISUAL") return this._handleVisualKey(ev);
      return false;
    }

    _handleInsertKey(ev) {
      if (ev.key === "Escape" || (ev.ctrlKey && ev.key === "[")) {
        ev.preventDefault();
        const loc = this._cursorLoc();
        this.setMode("NORMAL");
        this._moveTo(loc.row, Math.max(0, loc.col - 1));
        this.cb.onHideCompletions?.();
        return true;
      }

      if (ev.ctrlKey || ev.altKey) return false;

      const ch = ev.key.length === 1 ? ev.key : "";
      const now = Date.now();
      if (
        this.insertJPos >= 0 &&
        now - this.insertJTime <= INSERT_J_TIMEOUT_MS &&
        this.ta.selectionStart === this.insertJPos + 1 &&
        this.ta.selectionEnd === this.insertJPos + 1 &&
        this.ta.value[this.insertJPos] === "j"
      ) {
        if (ch === "j") {
          ev.preventDefault();
          const jPos = this.insertJPos;
          this._clearInsertJ();
          this.ta.value = this.ta.value.slice(0, jPos) + this.ta.value.slice(jPos + 1);
          const loc = posToRowCol(this.ta.value, jPos);
          this._emitChange();
          this.cb.onHideCompletions?.();
          this.setMode("NORMAL");
          this._moveTo(loc.row, Math.max(0, loc.col - 1));
          return true;
        }
      }

      this._clearInsertJ();
      if (ch === "j" && this.ta.selectionStart === this.ta.selectionEnd) {
        this.insertJTime = now;
        this.insertJPos = this.ta.selectionStart;
      }
      return false;
    }

    _handleNormalKey(ev) {
      const key = ev.key;
      const ch = key.length === 1 && !ev.ctrlKey && !ev.altKey ? key : "";
      const lines = getLines(this.ta.value);
      const { row, col } = this._cursorLoc();
      const line = lines[row];

      if (["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown"].includes(key)) {
        this.pending = "";
        this._notifyMode();
        return false;
      }

      // Ctrl 快捷操作（重做、半页滚动、数字增减）
      if (ev.ctrlKey && !ev.altKey) {
        const low = key.toLowerCase();
        const [preDigits] = splitPending(this.pending);
        const preCount = preDigits ? parseInt(preDigits, 10) : 1;
        if (low === "r") {
          ev.preventDefault();
          this.pending = "";
          this._notifyMode();
          this.redo(preCount);
          return true;
        }
        if (low === "d" || low === "u") {
          ev.preventDefault();
          this.pending = "";
          this._notifyMode();
          const { visibleCount } = this._visibleLineRange();
          const half = Math.max(4, Math.floor(visibleCount / 2)) * preCount;
          const targetRow = low === "d" ? Math.min(lines.length - 1, row + half) : Math.max(0, row - half);
          const targetLine = lines[targetRow] || "";
          const firstNb = targetLine.length - targetLine.trimStart().length;
          this._moveTo(targetRow, Math.min(firstNb, Math.max(0, targetLine.length - 1)));
          this.cb.onCenterCursor?.();
          return true;
        }
        if (low === "a" || low === "x") {
          ev.preventDefault();
          this.pending = "";
          this._notifyMode();
          const sign = low === "a" ? 1 : -1;
          if (this._adjustNumber(sign * preCount)) {
            this.lastEdit = { type: "adjustNum", sign, count: preCount };
          }
          return true;
        }
        return false;
      }

      if (key === "Escape") {
        if (this.pending) {
          ev.preventDefault();
          this.pending = "";
          this._notifyMode();
          return true;
        }
        this.cb.onClearSearch?.();
        return false;
      }

      if (["Shift", "Control", "Alt", "Meta", "CapsLock"].includes(key)) return false;

      const [preDigits, head, tail] = splitPending(this.pending);
      const preCount = preDigits ? parseInt(preDigits, 10) : 1;
      const hasPreCount = Boolean(preDigits);

      // 1) 操作符/单键前缀等待态
      if (head) {
        ev.preventDefault();
        if (head === "r") {
          this.pending = "";
          this._notifyMode();
          if (ch && col < line.length) {
            const endCol = Math.min(line.length, col + preCount);
            this._replaceRange(ch.repeat(endCol - col), { row, col }, { row, col: endCol });
            this._moveTo(row, Math.max(col, endCol - 1));
            this.lastEdit = { type: "replaceChar", ch, count: preCount };
          }
          return true;
        }

        if (head === "z") {
          this.pending = "";
          this._notifyMode();
          if (ch === "z") this.cb.onCenterCursor?.();
          return true;
        }

        if ("fFtT".includes(head)) {
          this.pending = "";
          this._notifyMode();
          if (ch) {
            this.lastFind = [head, ch];
            const target = findCharOnLine(lines, row, col, head, ch, preCount);
            if (target) this._moveTo(target.row, target.col);
          }
          return true;
        }

        if (head === "g") {
          // gc / gcc 注释切换
          if (tail === "c") {
            this.pending = "";
            this._notifyMode();
            if (ch === "c") {
              const endRow = Math.min(row + preCount - 1, lines.length - 1);
              this.toggleCommentLines(row, endRow);
              this.lastEdit = { type: "comment", count: preCount };
            }
            return true;
          }
          // gu / gU 大小写操作符
          if (tail === "u" || tail === "U") {
            const caseOp = tail === "u" ? "gu" : "gU";
            if (!ch) {
              this.pending = "";
              this._notifyMode();
              return true;
            }
            if (ch === tail) {
              this.pending = "";
              this._notifyMode();
              const endRow = Math.min(row + preCount - 1, lines.length - 1);
              this._applyOperator(
                caseOp,
                { row, col: 0 },
                { row: endRow, col: 0 },
                true,
                { type: "opLine", op: caseOp, count: preCount }
              );
              return true;
            }
            if (ch === "i" || ch === "a") {
              this.pending += ch;
              this._notifyMode();
              return true;
            }
            this.pending = "";
            this._notifyMode();
            const resolved = this._resolveOperatorMotion(lines, caseOp, ch, row, col, preCount);
            if (resolved) {
              this._applyOperator(caseOp, resolved[0], resolved[1], resolved[2], {
                type: "opMotion",
                op: caseOp,
                motion: ch,
                count: preCount,
              });
            }
            return true;
          }
          if ((tail === "ui" || tail === "ua" || tail === "Ui" || tail === "Ua") && ch) {
            const caseOp = tail[0] === "u" ? "gu" : "gU";
            const inner = tail[1] === "i";
            this.pending = "";
            this._notifyMode();
            const obj = this._resolveTextObject(lines, row, col, ch, inner);
            if (obj) {
              this._applyOperator(caseOp, obj[0], obj[1], false, {
                type: "opObj",
                op: caseOp,
                objChar: ch,
                inner,
              });
            }
            return true;
          }

          if (!tail) {
            if (ch === "c" || ch === "u" || ch === "U") {
              this.pending += ch;
              this._notifyMode();
              return true;
            }
            this.pending = "";
            this._notifyMode();
            if (ch === "g") {
              const targetRow = hasPreCount ? Math.max(0, Math.min(preCount - 1, lines.length - 1)) : 0;
              this._moveTo(targetRow, 0);
            } else if (ch === "e" || ch === "E") {
              let loc = { row, col };
              for (let i = 0; i < preCount; i++) {
                loc = wordEndBackward(lines, loc.row, loc.col, ch === "E");
              }
              this._moveTo(loc.row, loc.col);
            }
            return true;
          }

          this.pending = "";
          this._notifyMode();
          return true;
        }

        if ("dcy><".includes(head)) {
          const op = head;
          let j = 0;
          while (j < tail.length && /\d/.test(tail[j])) j++;
          const opDigits = tail.slice(0, j);
          const mod = tail.slice(j);
          const totalCount = preCount * (opDigits ? parseInt(opDigits, 10) : 1);

          if (!mod && /\d/.test(ch) && (ch !== "0" || opDigits)) {
            this.pending += ch;
            this._notifyMode();
            return true;
          }

          if (mod === "i" || mod === "a") {
            this.pending = "";
            this._notifyMode();
            if ("dcy".includes(op) && ch) {
              const obj = this._resolveTextObject(lines, row, col, ch, mod === "i");
              if (obj) {
                this._applyOperator(
                  op,
                  obj[0],
                  obj[1],
                  false,
                  op !== "y" ? { type: "opObj", op, objChar: ch, inner: mod === "i" } : null
                );
              }
            }
            return true;
          }

          if ("fFtT".includes(mod) && mod.length === 1) {
            this.pending = "";
            this._notifyMode();
            if ("dcy".includes(op) && ch) {
              this.lastFind = [mod, ch];
              const target = findCharOnLine(lines, row, col, mod, ch, totalCount);
              if (target) {
                if (mod === "f" || mod === "t") {
                  this._applyOperator(op, { row, col }, { row, col: Math.min(target.col + 1, line.length) }, false);
                } else {
                  this._applyOperator(op, target, { row, col }, false);
                }
              }
            }
            return true;
          }

          if (mod === "g") {
            this.pending = "";
            this._notifyMode();
            if (ch === "g") this._applyOperator(op, { row: 0, col: 0 }, { row, col: 0 }, true);
            return true;
          }

          if (ch === op) {
            this.pending = "";
            this._notifyMode();
            const endRow = Math.min(row + totalCount - 1, lines.length - 1);
            this._applyOperator(
              op,
              { row, col: 0 },
              { row: endRow, col: 0 },
              true,
              op !== "y" ? { type: "opLine", op, count: totalCount } : null
            );
            return true;
          }

          if ("dcy".includes(op) && "iafFtTg".includes(ch) && ch) {
            this.pending += ch;
            this._notifyMode();
            return true;
          }

          if ((op === ">" || op === "<") && ch === "g") {
            this.pending += ch;
            this._notifyMode();
            return true;
          }

          if ("dcy".includes(op) && ch === "s") {
            this.pending = "";
            this._notifyMode();
            const obj = this._resolveSentenceObject(lines, row, col, op === "c");
            if (obj) {
              this._applyOperator(
                op,
                obj[0],
                obj[1],
                false,
                op !== "y" ? { type: "opObj", op, objChar: "s", inner: op === "c" } : null
              );
            }
            return true;
          }

          this.pending = "";
          this._notifyMode();
          const resolved = this._resolveOperatorMotion(lines, op, ch, row, col, totalCount);
          if (resolved) {
            this._applyOperator(
              op,
              resolved[0],
              resolved[1],
              resolved[2],
              op !== "y" ? { type: "opMotion", op, motion: ch, count: totalCount } : null
            );
          }
          return true;
        }

        this.pending = "";
        this._notifyMode();
        return true;
      }

      // 2) 前置数字计数
      if (ch && /\d/.test(ch) && (ch !== "0" || hasPreCount)) {
        ev.preventDefault();
        this.pending += ch;
        this._notifyMode();
        return true;
      }

      // 3) 进入等待态的操作符/前缀
      if (ch && "gzdyc><fFtTr".includes(ch)) {
        ev.preventDefault();
        this.pending += ch;
        this._notifyMode();
        return true;
      }

      if (hasPreCount) {
        this.pending = "";
        this._notifyMode();
      }

      // 悬浮文档与诊断（Neovim LSP 习惯：Shift+K）
      if (ch === "K") {
        ev.preventDefault();
        this.cb.onHover?.();
        return true;
      }

      // 命令栏与搜索
      if (ch === ":" || ch === "/" || ch === "?") {
        ev.preventDefault();
        this.cb.onOpenCommandBar?.(ch);
        return true;
      }
      if (ch === "n" || ch === "N") {
        ev.preventDefault();
        this.cb.onSearchNext?.(ch === "N");
        return true;
      }
      if (ch === "*" || ch === "#") {
        ev.preventDefault();
        const word = extractWordAt(line, col);
        if (word) this.cb.onSearchWord?.(word, ch === "*");
        return true;
      }
      if (ch === ".") {
        ev.preventDefault();
        this._repeatLastEdit(hasPreCount ? preCount : null);
        return true;
      }

      if (ch && this._handleMotion(lines, ch, row, col, preCount, hasPreCount)) {
        ev.preventDefault();
        return true;
      }

      if (ch === "v") {
        ev.preventDefault();
        this.visualAnchor = { row, col };
        this.visualHead = { row, col };
        this.visualLinewise = false;
        this.setMode("VISUAL");
        this._updateVisualSelection();
        return true;
      }
      if (ch === "V") {
        ev.preventDefault();
        this.visualAnchor = { row, col: 0 };
        this.visualHead = { row, col: line.length };
        this.visualLinewise = true;
        this.setMode("VISUAL");
        this._updateVisualSelection();
        return true;
      }
      if (ch === "i") {
        ev.preventDefault();
        this.setMode("INSERT");
        this._beginInsertSession({ type: "insert", cmd: "i" });
        return true;
      }
      if (ch === "a") {
        ev.preventDefault();
        this.setMode("INSERT");
        this._setCursor({ row, col: Math.min(col + 1, line.length) });
        this._beginInsertSession({ type: "insert", cmd: "a" });
        return true;
      }
      if (ch === "I") {
        ev.preventDefault();
        const first = line.length - line.trimStart().length;
        this.setMode("INSERT");
        this._setCursor({ row, col: first });
        this._beginInsertSession({ type: "insert", cmd: "I" });
        return true;
      }
      if (ch === "A") {
        ev.preventDefault();
        this.setMode("INSERT");
        this._setCursor({ row, col: line.length });
        this._beginInsertSession({ type: "insert", cmd: "A" });
        return true;
      }
      if (ch === "o") {
        ev.preventDefault();
        const indent = indentAfterLine(line);
        this._replaceRange("\n" + indent, { row, col: line.length }, { row, col: line.length });
        this.setMode("INSERT");
        this._setCursor({ row: row + 1, col: indent.length });
        this._beginInsertSession({ type: "insert", cmd: "o" });
        return true;
      }
      if (ch === "O") {
        ev.preventDefault();
        const indent = leadingSpaces(line);
        this._replaceRange(indent + "\n", { row, col: 0 }, { row, col: 0 });
        this.setMode("INSERT");
        this._setCursor({ row, col: indent.length });
        this._beginInsertSession({ type: "insert", cmd: "O" });
        return true;
      }
      if (ch === "s") {
        ev.preventDefault();
        if (col < line.length) {
          const endCol = Math.min(line.length, col + preCount);
          this.register = line.slice(col, endCol);
          this.registerLinewise = false;
          this._replaceRange("", { row, col }, { row, col: endCol });
        }
        this.setMode("INSERT");
        this._beginInsertSession({ type: "insert", cmd: "s", count: preCount });
        return true;
      }
      if (ch === "S") {
        ev.preventDefault();
        const endRow = Math.min(row + preCount - 1, lines.length - 1);
        this._applyOperator("c", { row, col: 0 }, { row: endRow, col: 0 }, true, {
          type: "opLine",
          op: "c",
          count: preCount,
        });
        return true;
      }
      if (ch === "Y") {
        ev.preventDefault();
        const endRow = Math.min(row + preCount - 1, lines.length - 1);
        this._applyOperator("y", { row, col: 0 }, { row: endRow, col: 0 }, true);
        return true;
      }
      if (ch === "C") {
        ev.preventDefault();
        this.register = line.slice(col);
        this.registerLinewise = false;
        this._replaceRange("", { row, col }, { row, col: line.length });
        this.setMode("INSERT");
        this._beginInsertSession({ type: "insert", cmd: "C" });
        return true;
      }
      if (ch === "D") {
        ev.preventDefault();
        this.register = line.slice(col);
        this.registerLinewise = false;
        this._replaceRange("", { row, col }, { row, col: line.length });
        this._moveTo(row, Math.max(0, col - 1));
        this.lastEdit = { type: "D" };
        return true;
      }
      if (ch === "x") {
        ev.preventDefault();
        if (col < line.length) {
          const endCol = Math.min(line.length, col + preCount);
          this.register = line.slice(col, endCol);
          this.registerLinewise = false;
          this._replaceRange("", { row, col }, { row, col: endCol });
          this._moveTo(row, col);
          this.lastEdit = { type: "x", count: preCount };
        }
        return true;
      }
      if (ch === "X") {
        ev.preventDefault();
        if (col > 0) {
          const startCol = Math.max(0, col - preCount);
          this.register = line.slice(startCol, col);
          this.registerLinewise = false;
          this._replaceRange("", { row, col: startCol }, { row, col });
          this._moveTo(row, startCol);
          this.lastEdit = { type: "X", count: preCount };
        }
        return true;
      }
      if (ch === "~") {
        ev.preventDefault();
        if (col < line.length) {
          const endCol = Math.min(line.length, col + preCount);
          const swapped = line
            .slice(col, endCol)
            .split("")
            .map((c) => (c === c.toUpperCase() ? c.toLowerCase() : c.toUpperCase()))
            .join("");
          this._replaceRange(swapped, { row, col }, { row, col: endCol });
          this._moveTo(row, Math.min(endCol, Math.max(0, line.length - 1)));
          this.lastEdit = { type: "tilde", count: preCount };
        }
        return true;
      }
      if (ch === "p") {
        ev.preventDefault();
        this._paste(true, preCount);
        this.lastEdit = { type: "paste", after: true, count: preCount };
        return true;
      }
      if (ch === "P") {
        ev.preventDefault();
        this._paste(false, preCount);
        this.lastEdit = { type: "paste", after: false, count: preCount };
        return true;
      }
      if (ch === "J") {
        ev.preventDefault();
        this._joinLines(preCount);
        this.lastEdit = { type: "J", count: preCount };
        return true;
      }
      if (ch === "u") {
        ev.preventDefault();
        this.undo(preCount);
        return true;
      }

      // 拦截 NORMAL 模式下其余会改动文本的按键
      if (ch || ["Backspace", "Delete", "Enter", "Tab"].includes(key)) {
        ev.preventDefault();
        return true;
      }
      return false;
    }

    _handleVisualKey(ev) {
      const key = ev.key;
      const ch = key.length === 1 && !ev.ctrlKey && !ev.altKey ? key : "";
      const lines = getLines(this.ta.value);
      const head = this.visualHead || this._cursorLoc();

      if (["Shift", "Control", "Alt", "Meta", "CapsLock"].includes(key)) return false;

      if (
        key === "Escape" ||
        (ch === "v" && !this.visualLinewise) ||
        (ch === "V" && this.visualLinewise)
      ) {
        ev.preventDefault();
        const target = this.visualHead || this._cursorLoc();
        this.setMode("NORMAL");
        this._setCursor(clampLoc(lines, target.row, target.col, false));
        return true;
      }

      // Visual 模式下按 : 打开命令栏
      if (ch === ":") {
        ev.preventDefault();
        this.setMode("NORMAL");
        this.cb.onOpenCommandBar?.(":");
        return true;
      }

      // Visual 模式下交换选区首尾
      if (ch === "o") {
        ev.preventDefault();
        const tmp = this.visualAnchor;
        this.visualAnchor = this.visualHead;
        this.visualHead = tmp;
        this._updateVisualSelection();
        return true;
      }

      if (this.pending) {
        ev.preventDefault();
        const p = this.pending;
        this.pending = "";
        this._notifyMode();
        if (p === "g") {
          if (ch === "g") {
            this._moveTo(0, 0);
            return true;
          }
          if (ch === "c") {
            const [s, e] = sortLocs(this.visualAnchor || head, head);
            this.toggleCommentLines(s.row, e.row);
            this.setMode("NORMAL");
            return true;
          }
          return true;
        }
        if (p === "i" || p === "a") {
          if (ch) {
            const obj = this._resolveTextObject(lines, head.row, head.col, ch, p === "i");
            if (obj && cmpLoc(obj[0], obj[1]) < 0) {
              this.visualLinewise = false;
              this.visualAnchor = obj[0];
              const endRow = obj[1].row;
              const endCol = Math.max(0, obj[1].col - 1);
              this.visualHead = { row: endRow, col: endCol };
              this._updateVisualSelection();
            }
          }
          return true;
        }
        if ("fFtT".includes(p) && ch) {
          this.lastFind = [p, ch];
          const target = findCharOnLine(lines, head.row, head.col, p, ch, 1);
          if (target) this._moveTo(target.row, target.col);
          return true;
        }
        return true;
      }

      if (ch && "gfFtTia".includes(ch)) {
        ev.preventDefault();
        this.pending = ch;
        this._notifyMode();
        return true;
      }

      if (ch && this._handleMotion(lines, ch, head.row, head.col)) {
        ev.preventDefault();
        return true;
      }

      const [start, end] = sortLocs(this.visualAnchor || head, head);

      if (ch === "J") {
        ev.preventDefault();
        const span = Math.max(1, end.row - start.row);
        this.setMode("NORMAL");
        this._setCursor({ row: start.row, col: 0 });
        this._joinLines(span);
        return true;
      }

      if (this.visualLinewise) {
        if (ch === ">") {
          ev.preventDefault();
          this._indentLines(start.row, end.row, 1);
          this.setMode("NORMAL");
          return true;
        }
        if (ch === "<") {
          ev.preventDefault();
          this._indentLines(start.row, end.row, -1);
          this.setMode("NORMAL");
          return true;
        }
        if (ch === "u" || ch === "U") {
          ev.preventDefault();
          this._transformCaseRange(
            { row: start.row, col: 0 },
            { row: end.row, col: lines[end.row].length },
            ch === "u" ? "lower" : "upper"
          );
          this.setMode("NORMAL");
          return true;
        }
        if (ch === "p" || ch === "P") {
          ev.preventDefault();
          this._pasteOverVisual(start, end, true);
          return true;
        }
        if ("ydxc".includes(ch) && ch) {
          ev.preventDefault();
          const op = ch === "x" ? "d" : ch;
          this._applyOperator(op, { row: start.row, col: 0 }, { row: end.row, col: 0 }, true);
          if (op !== "c") this.setMode("NORMAL");
          return true;
        }
        if (ch || ["Backspace", "Delete", "Enter", "Tab"].includes(key)) {
          ev.preventDefault();
          return true;
        }
        return false;
      }

      const endInc = {
        row: end.row,
        col: end.col < lines[end.row].length ? end.col + 1 : end.col,
      };

      if (ch === ">") {
        ev.preventDefault();
        this._indentLines(start.row, end.row, 1);
        this.setMode("NORMAL");
        return true;
      }
      if (ch === "<") {
        ev.preventDefault();
        this._indentLines(start.row, end.row, -1);
        this.setMode("NORMAL");
        return true;
      }
      if (ch === "u" || ch === "U") {
        ev.preventDefault();
        this._transformCaseRange(start, endInc, ch === "u" ? "lower" : "upper");
        this.setMode("NORMAL");
        return true;
      }
      if (ch === "~") {
        ev.preventDefault();
        const selected = this._extractText(lines, start, endInc);
        const swapped = selected
          .split("")
          .map((c) => (c === c.toUpperCase() ? c.toLowerCase() : c.toUpperCase()))
          .join("");
        this._replaceRange(swapped, start, endInc);
        this.setMode("NORMAL");
        this._moveTo(start.row, start.col);
        return true;
      }
      if (ch === "p" || ch === "P") {
        ev.preventDefault();
        this._pasteOverVisual(start, endInc, false);
        return true;
      }
      if ("ydxc".includes(ch) && ch) {
        ev.preventDefault();
        const op = ch === "x" ? "d" : ch;
        this._applyOperator(op, start, endInc, false);
        if (op !== "c") this.setMode("NORMAL");
        return true;
      }
      if (ch || ["Backspace", "Delete", "Enter", "Tab"].includes(key)) {
        ev.preventDefault();
        return true;
      }
      return false;
    }
  }

  window.OnmyojiVim = { VimController };
})();
