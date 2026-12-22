"""外部 DSL 目录自动加载（ScriptStore）与 Neovim LSP（onmyoji.dsl_lsp）单元测试。"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

from onmyoji.dsl import ScriptStore
from onmyoji.dsl_lsp import (
    DSLLanguageServer,
    compute_completions,
    compute_diagnostics,
    compute_hover,
    compute_signature_help,
)


def _encode_lsp_messages(messages: list[dict[str, Any]]) -> bytes:
    chunks: list[bytes] = []
    for msg in messages:
        body = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        chunks.append(f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body)
    return b"".join(chunks)


def _decode_lsp_stream(raw: bytes) -> list[dict[str, Any]]:
    buf = io.BytesIO(raw)
    out: list[dict[str, Any]] = []
    while True:
        length = None
        while True:
            line = buf.readline()
            if not line:
                return out
            if line in (b"\r\n", b"\n"):
                break
            decoded = line.decode("ascii", errors="ignore").strip()
            if decoded.lower().startswith("content-length:"):
                length = int(decoded.split(":", 1)[1].strip())
        if length is None:
            return out
        payload = buf.read(length)
        if not payload:
            return out
        out.append(json.loads(payload.decode("utf-8")))


# ---------------------------------------------------------------------------
# 1. ScriptStore 外部目录自动扫描与热重载
# ---------------------------------------------------------------------------
def test_script_store_loads_and_reloads_external_oas_files(tmp_path: Path) -> None:
    json_path = tmp_path / "custom_scripts.json"
    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir()

    # JSON 中先有一个同名脚本
    json_path.write_text(
        json.dumps([{"name": "日常", "code": "explore.run(chapters=1)"}], ensure_ascii=False),
        encoding="utf-8",
    )
    # 外部目录中的 .oas 覆盖同名 JSON，并支持子目录与 .dsl
    oas_file = scripts_dir / "日常.oas"
    oas_file.write_text("explore.run(chapters=3, preset_team='探索')\n", encoding="utf-8")
    nested = scripts_dir / "御魂" / "魂土.dsl"
    nested.parent.mkdir()
    nested.write_text("soul_zone.run(dungeon='orochi', stage='悲鸣', max_battles=10)\n", encoding="utf-8")
    # 非脚本文件（如 README.md）应被忽略
    (scripts_dir / "README.md").write_text("# readme\n", encoding="utf-8")

    store = ScriptStore(path=json_path, scripts_dir=scripts_dir)
    names = {s.name for s in store.list_all()}
    assert names == {"日常", "御魂/魂土"}
    daily = store.get("日常")
    assert daily is not None
    assert "chapters=3" in daily.code
    assert daily.source_path == oas_file

    # 无变更时 reload_if_changed 返回 False
    assert store.reload_if_changed() is False

    # 外部编辑器新增文件 -> 自动检测到变更
    new_file = scripts_dir / "突破速刷.oas"
    new_file.write_text("realm_raid.run(rounds=2, preset_team='结界突破/速攻')\n", encoding="utf-8")
    assert store.reload_if_changed() is True
    assert store.get("突破速刷") is not None

    # 通过 store.save 修改文件型脚本时应同步写回磁盘 .oas
    store.save("日常", "explore.run(chapters=5, preset_team='探索')\n")
    assert "chapters=5" in oas_file.read_text(encoding="utf-8")

    # 通过 store.delete 删除文件型脚本时应删除磁盘文件
    assert store.delete("突破速刷") is True
    assert not new_file.exists()


# ---------------------------------------------------------------------------
# 2. LSP 核心功能单元测试（诊断 / 补全 / 签名 / 悬停）
# ---------------------------------------------------------------------------
def test_lsp_diagnostics_valid_and_invalid() -> None:
    valid_code = (
        "exp_p = explore.preset(difficulty='hard', preset_team='探索')\n"
        "exp_p.run(chapters=2)\n"
        "soul_zone.run(dungeon='orochi', stage='悲鸣', max_battles=10, preset_team='御魂/魂土20s')\n"
    )
    assert compute_diagnostics(valid_code) == []

    # 未知参数错误应定位到第 2 行
    bad_code = "explore.run(chapters=1)\nrealm_raid.run(unknown_arg=123)\n"
    diags = compute_diagnostics(bad_code)
    assert len(diags) == 1
    assert diags[0]["severity"] == 1
    assert diags[0]["source"] == "onmyoji-dsl"
    assert diags[0]["range"]["start"]["line"] == 1
    assert "unknown_arg" in diags[0]["message"]


def test_lsp_completion_signature_and_hover() -> None:
    # 1. 参数补全（含 preset_team=）
    code = "soul_zone.run(pre"
    items = compute_completions(code, 0, len(code))
    labels = [it["label"] for it in items]
    assert "preset_team=" in labels

    # 2. 签名提示（含 preset 变量类型推断与 activeParameter）
    sig_code = "s = soul_zone.preset(dungeon='orochi')\ns.run(stage='悲鸣', "
    sig = compute_signature_help(sig_code, 1, len("s.run(stage='悲鸣', "))
    assert sig is not None
    assert sig["activeParameter"] == 1
    assert "soul_zone.run" in sig["signatures"][0]["label"]
    assert "preset_team" in sig["signatures"][0]["label"]

    # 3. Hover 文档（任务方法 / preset 变量 / 参数）
    hover_method = compute_hover("explore.run(chapters=2)", 0, 9)
    assert hover_method is not None
    assert "explore.run" in hover_method["contents"]["value"]

    hover_preset = compute_hover("p = realm_raid.preset()\np.run(rounds=1)", 1, 3)
    assert hover_preset is not None
    assert "realm_raid.run" in hover_preset["contents"]["value"]

    hover_param = compute_hover("explore.run(preset_team='探索')", 0, 15)
    assert hover_param is not None
    assert "preset_team" in hover_param["contents"]["value"]


# ---------------------------------------------------------------------------
# 3. LSP stdio JSON-RPC 2.0 端到端协议测试
# ---------------------------------------------------------------------------
def test_lsp_stdio_roundtrip() -> None:
    uri = "file:///tmp/test_script.oas"
    req_bytes = _encode_lsp_messages(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "initialized", "params": {}},
            {
                "jsonrpc": "2.0",
                "method": "textDocument/didOpen",
                "params": {
                    "textDocument": {
                        "uri": uri,
                        "languageId": "onmyoji_dsl",
                        "version": 1,
                        "text": "explore.run(pre",
                    }
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "textDocument/completion",
                "params": {
                    "textDocument": {"uri": uri},
                    "position": {"line": 0, "character": 15},
                },
            },
            {
                "jsonrpc": "2.0",
                "method": "textDocument/didChange",
                "params": {
                    "textDocument": {"uri": uri, "version": 2},
                    "contentChanges": [{"text": "explore.run(chapters=2, preset_team='探索')\n"}],
                },
            },
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "textDocument/hover",
                "params": {
                    "textDocument": {"uri": uri},
                    "position": {"line": 0, "character": 9},
                },
            },
            {"jsonrpc": "2.0", "id": 4, "method": "shutdown", "params": None},
            {"jsonrpc": "2.0", "method": "exit", "params": None},
        ]
    )

    in_buf = io.BytesIO(req_bytes)
    out_buf = io.BytesIO()
    server = DSLLanguageServer(in_stream=in_buf, out_stream=out_buf)
    exit_code = server.serve_forever()
    assert exit_code == 0

    responses = _decode_lsp_stream(out_buf.getvalue())
    # initialize response
    init_resp = next(r for r in responses if r.get("id") == 1)
    assert init_resp["result"]["serverInfo"]["name"] == "onmyoji-dsl-lsp"
    assert init_resp["result"]["capabilities"]["hoverProvider"] is True

    # didOpen had incomplete syntax -> 1 diagnostic; didChange fixed it -> 0 diagnostics
    diag_notifs = [r for r in responses if r.get("method") == "textDocument/publishDiagnostics"]
    assert len(diag_notifs) == 2
    assert len(diag_notifs[0]["params"]["diagnostics"]) == 1
    assert diag_notifs[1]["params"]["diagnostics"] == []

    # completion returned preset_team=
    comp_resp = next(r for r in responses if r.get("id") == 2)
    comp_labels = [it["label"] for it in comp_resp["result"]["items"]]
    assert "preset_team=" in comp_labels

    # hover returned explore.run docs
    hover_resp = next(r for r in responses if r.get("id") == 3)
    assert "explore.run" in hover_resp["result"]["contents"]["value"]


def test_lsp_high_level_hover_phrases_and_keywords() -> None:
    from onmyoji.dsl_lsp import compute_hover

    code = (
        "stop when stamina < 30\n"
        "whenever tickets full:\n"
        "    orochi 11\n"
        "on storage_full:\n"
        "    return courtyard\n"
    )
    h_stop = compute_hover(code, 0, 2)
    assert h_stop is not None
    assert "stop when" in h_stop["contents"]["value"]

    h_tickets = compute_hover(code, 1, 12)
    assert h_tickets is not None
    assert "tickets" in h_tickets["contents"]["value"]

    h_orochi = compute_hover(code, 2, 6)
    assert h_orochi is not None
    assert "orochi" in h_orochi["contents"]["value"]

    h_event = compute_hover(code, 3, 5)
    assert h_event is not None
    assert "storage_full" in h_event["contents"]["value"]

    h_return = compute_hover(code, 4, 6)
    assert h_return is not None
    assert "return courtyard" in h_return["contents"]["value"]

