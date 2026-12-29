"""OnmyojiTUI Textual CSS theme definition."""

ONMYOJI_TUI_CSS = """
    /* Catppuccin Macchiato 柔光雾面配色（更通透的灰蓝紫层次，避免纯黑死板） */
    Screen {
        background: #24273a;
        color: #cad3f5;
        scrollbar-background: #24273a;
        scrollbar-background-hover: #24273a;
        scrollbar-background-active: #24273a;
        scrollbar-color: #494d64;
        scrollbar-color-hover: #6e738d;
        scrollbar-color-active: #b7bdf8;
        scrollbar-corner-color: #24273a;
    }

    * {
        scrollbar-background: #24273a;
        scrollbar-background-hover: #24273a;
        scrollbar-background-active: #24273a;
        scrollbar-color: #494d64;
        scrollbar-color-hover: #6e738d;
        scrollbar-color-active: #b7bdf8;
        scrollbar-corner-color: #24273a;
    }

    /* 全局输入与下拉控件 */
    Input {
        background: transparent;
        color: #cad3f5;
        border: none;
        padding: 0 1;
    }

    Input:focus {
        background: #363a4f;
        color: #cad3f5;
    }

    Input > .input--placeholder {
        color: #6e738d;
    }

    Select {
        background: transparent;
        border: none;
    }

    Select > SelectCurrent {
        background: transparent;
        color: #cad3f5;
        border: none;
        padding: 0 1;
    }

    Select:focus > SelectCurrent {
        background: #363a4f;
        color: #b7bdf8;
    }

    Select > SelectOverlay {
        background: #24273a;
        border: round #6e738d;
        color: #cad3f5;
    }

    /* 复选框：使用实心底色渲染左右半块，消除 Textual ansi_default 导致的白竖条 */
    Checkbox {
        background: transparent;
        color: #cad3f5;
        border: none;
        padding: 0 1 0 0;
    }

    Checkbox:focus {
        background: #363a4f;
        color: #b7bdf8;
    }

    Checkbox > .toggle--button {
        background: #363a4f;
        color: #6e738d;
    }

    Checkbox.-on > .toggle--button {
        background: #363a4f;
        color: #a6da95;
        text-style: bold;
    }

    Checkbox.-on {
        color: #a6da95;
    }

    Button {
        border: none;
        background: #363a4f;
        color: #cad3f5;
    }

    Button:hover {
        background: #494d64;
        color: #cad3f5;
    }

    Button:focus {
        text-style: bold;
    }

    Button:disabled {
        background: #2e3248;
        color: #5b6078;
        opacity: 1;
    }

    #top-bar {
        height: 2;
        background: #1e2030;
        border-bottom: solid #363a4f;
        padding: 0 1;
        align: left middle;
    }

    #brand-title {
        width: auto;
        color: #eed49f;
        text-style: bold;
        margin-right: 2;
    }

    #btn-run-toggle {
        min-width: 12;
        height: 1;
        margin-right: 1;
        background: #274038;
        color: #a6da95;
        text-style: bold;
    }

    #btn-run-toggle:hover {
        background: #315247;
        color: #a6da95;
    }

    #btn-run-toggle.-error {
        background: #442733;
        color: #ed8796;
    }

    #btn-run-toggle.-error:hover {
        background: #573141;
        color: #ed8796;
    }

    #btn-pause {
        min-width: 8;
        height: 1;
        margin-right: 1;
        background: #423929;
        color: #eed49f;
    }

    #btn-pause:hover {
        background: #544934;
        color: #eed49f;
    }

    #btn-pause:disabled {
        background: #2e3248;
        color: #5b6078;
    }

    #select-schedule-profile {
        width: 15;
        margin-right: 1;
    }

    #top-spacer {
        width: 1fr;
    }

    #top-state-pill {
        width: auto;
        text-style: bold;
        color: #939ab7;
    }

    TabbedContent {
        height: 1fr;
        background: #24273a;
    }

    Tabs {
        height: 2;
        background: #1e2030;
        border-bottom: solid #363a4f;
    }

    Tab {
        height: 1;
        padding: 0 2;
        background: #1e2030;
        color: #939ab7;
    }

    Tab:hover {
        color: #cad3f5;
    }

    Tab.-active {
        color: #b7bdf8;
        text-style: bold;
    }

    Underline > .underline--bar {
        color: #b7bdf8;
        background: #363a4f;
    }

    ContentSwitcher {
        height: 1fr;
        background: #24273a;
    }

    TabPane {
        height: 1fr;
        background: #24273a;
        padding: 1 1 0 1;
    }

    /* 默认精简状态卡片（3 行紧凑展示：基础状态 / 资源战绩 / 独占整行实时进度） */
    #status-card {
        height: auto;
        background: #2b2f45;
        border: round #494d64;
        padding: 0 1;
        margin-bottom: 1;
    }

    .status-row {
        height: 1;
        align: left middle;
    }

    .metric {
        width: 1fr;
        color: #cad3f5;
        margin-right: 1;
        overflow: hidden;
        text-wrap: nowrap;
    }

    .metric-last {
        width: 1fr;
        color: #cad3f5;
        overflow: hidden;
        text-wrap: nowrap;
    }

    #metric-progress {
        width: 1fr;
        color: #8bd5ca;
        margin-right: 1;
        overflow: hidden;
        text-wrap: nowrap;
    }

    #metric-eta {
        width: auto;
        color: #939ab7;
        text-wrap: nowrap;
    }

    /* 主体双栏：左侧配置 + 右侧执行顺序 */
    #workspace {
        height: 1fr;
        background: #24273a;
    }

    #config-card {
        width: 1.25fr;
        height: 1fr;
        background: #2b2f45;
        border: round #494d64;
        padding: 0 1;
        margin-right: 1;
    }

    #config-card:focus-within {
        border: round #b7bdf8;
    }

    #queue-card {
        width: 1fr;
        height: 1fr;
        background: #2b2f45;
        border: round #494d64;
        padding: 0 1;
    }

    #queue-card:focus-within {
        border: round #b7bdf8;
    }

    .card-header {
        height: 1;
        align: left middle;
        margin-bottom: 1;
    }

    .card-title {
        width: auto;
        color: #eed49f;
        text-style: bold;
        margin-right: 1;
    }

    #select-task-type {
        width: 1fr;
    }

    /* 禁止横向滚动条溢出，所有表单字段自适应宽度 */
    #config-scroll {
        height: 1fr;
        min-height: 3;
        background: #2b2f45;
        overflow-y: auto;
        overflow-x: hidden;
        scrollbar-size: 1 1;
        padding-right: 1;
    }

    #form-explore, #form-realm, #form-soul-zone, #form-awakening-zone,
    #form-wanted-quests, #form-secret-zone, #form-shikigami-challenge,
    #form-equip-souls, #form-script {
        height: auto;
        width: 100%;
    }

    .form-row {
        height: 1;
        width: 100%;
        margin-bottom: 0;
        align: left middle;
    }

    .field-label {
        width: 10;
        color: #939ab7;
        text-wrap: nowrap;
    }

    .field-input {
        width: 1fr;
        min-width: 10;
    }

    .buff-row {
        height: 1;
        width: 100%;
        margin-bottom: 0;
        align: left middle;
    }

    .buff-row Checkbox {
        width: auto;
        margin-right: 0;
        padding: 0 1 0 0;
    }

    .section-divider {
        height: 1;
        color: #eed49f;
        text-style: bold;
        margin-top: 1;
    }

    #script-preview {
        height: auto;
        background: #24273a;
        border: round #494d64;
        padding: 0 1;
        color: #cad3f5;
        margin-bottom: 1;
    }

    #btn-edit-current-script {
        width: auto;
        height: 1;
        background: #363a4f;
        color: #b7bdf8;
    }

    #btn-add-task {
        width: 100%;
        height: 1;
        margin-top: 1;
        background: #363a4f;
        color: #b7bdf8;
        text-style: bold;
    }

    #btn-add-task:hover {
        background: #494d64;
        color: #cad3f5;
    }

    #chk-return-courtyard {
        width: auto;
    }

    #queue-header-spacer {
        width: 1fr;
    }

    #queue-empty-hint {
        height: auto;
        color: #939ab7;
        padding: 0 1;
    }

    #queue-list {
        height: 1fr;
        min-height: 2;
        overflow-y: auto;
        overflow-x: hidden;
        scrollbar-size: 1 1;
        background: #24273a;
        border: round #494d64;
        padding: 0;
    }

    #queue-list > ListItem {
        padding: 0 1;
        height: auto;
        background: transparent;
        color: #cad3f5;
    }

    #queue-list > ListItem.-hovered {
        background: #30344b;
    }

    #queue-list > ListItem.-highlight {
        background: #3b405d;
        color: #f4dbd6;
        border-left: thick #b7bdf8;
    }

    #queue-list:focus > ListItem.-highlight {
        background: #454b6e;
        color: #ffffff;
        border-left: thick #eed49f;
    }

    #queue-actions {
        height: 1;
        margin-top: 1;
        align: left middle;
    }

    #queue-actions Button {
        min-width: 7;
        height: 1;
        margin-right: 1;
        background: #363a4f;
        color: #cad3f5;
    }

    #queue-actions Button:hover {
        background: #494d64;
    }

    #btn-remove {
        background: #442733;
        color: #ed8796;
    }

    #btn-remove:hover {
        background: #573141;
        color: #ed8796;
    }

    /* 独立单行提示条 */
    #app-notice-bar {
        height: 1;
        width: 100%;
        padding: 0 1;
        background: #2b2f45;
        color: #cad3f5;
        border-left: thick #b7bdf8;
    }

    #app-notice-bar.-information {
        border-left: thick #a6da95;
        color: #a6da95;
    }

    #app-notice-bar.-warning {
        border-left: thick #eed49f;
        color: #eed49f;
    }

    #app-notice-bar.-error {
        border-left: thick #ed8796;
        color: #ed8796;
    }

    /* 日志页签（默认隐藏） */
    #log-toolbar {
        height: 1;
        margin-bottom: 1;
        align: left middle;
    }

    #select-log-level {
        width: 18;
        margin-right: 1;
    }

    #btn-clear-log {
        min-width: 8;
        height: 1;
        margin-right: 2;
    }

    #log-file-hint {
        color: #9399b2;
    }

    #log-view {
        height: 1fr;
        background: #24273a;
        border: round #494d64;
        padding: 0 1;
    }

    Footer {
        background: #1e2030;
        color: #939ab7;
    }

    Footer > .footer--key {
        background: #1e2030;
        color: #b7bdf8;
        text-style: bold;
    }

    Footer > .footer--description {
        background: #1e2030;
        color: #939ab7;
    }

    FooterKey {
        background: #1e2030;
    }

    FooterKey > .footer-key--key {
        background: #1e2030;
        color: #b7bdf8;
        text-style: bold;
    }

    FooterKey > .footer-key--description {
        background: #1e2030;
        color: #939ab7;
    }

    .hidden {
        display: none;
    }
"""
