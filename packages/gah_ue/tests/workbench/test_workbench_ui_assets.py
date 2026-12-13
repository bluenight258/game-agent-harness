"""Workbench 离线零 CDN 前端静态资源、路由对齐与安全渲染测试。"""

from __future__ import annotations

from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess

from ue_harness.workbench import WorkbenchRuntime, create_workbench_app

REPO_ROOT = Path(__file__).resolve().parents[2]
STATIC_DIR = REPO_ROOT / "src" / "ue_harness" / "workbench" / "static"


class _TagAuditParser(HTMLParser):
    """解析 HTML 结构以收集标签、id 属性及外部资源引用。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.external_refs: list[tuple[str, str]] = []
        self.inline_scripts: list[str] = []
        self.input_types: dict[str, str] = {}
        self.svg_ids: set[str] = set()
        self.classes_by_id: dict[str, set[str]] = {}
        self.option_values: set[str] = set()
        self._in_script = False
        self._current_script: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        elem_id = attr_map.get("id")
        if elem_id:
            self.ids.add(elem_id)
            cls_val = attr_map.get("class", "")
            self.classes_by_id[elem_id] = {c for c in cls_val.split() if c}
            if tag.lower() == "svg":
                self.svg_ids.add(elem_id)
        if tag.lower() == "input" and elem_id:
            self.input_types[elem_id] = attr_map.get("type", "text").lower()
        if tag.lower() == "option":
            self.option_values.add(attr_map.get("value", ""))

        for attr_name in ("src", "href", "poster", "data"):
            val = attr_map.get(attr_name, "").strip()
            if val.lower().startswith(("http://", "https://", "//")):
                self.external_refs.append((f"{tag}.{attr_name}", val))

        if tag.lower() == "script":
            self._in_script = True
            self._current_script = []

    def handle_data(self, data: str) -> None:
        if self._in_script:
            self._current_script.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "script" and self._in_script:
            body = "".join(self._current_script).strip()
            if body:
                self.inline_scripts.append(body)
            self._in_script = False
            self._current_script = []


def _extract_js_workbench_routes(js_text: str) -> list[str]:
    """提取 app.js 中所有 `/api/workbench/...` 字面量与模板字面量路径。"""
    pattern = re.compile(r"""(['"`])(/api/workbench(?:/[^'"`?\s]*)*)\1""")
    routes: list[str] = []
    for _quote, raw_path in pattern.findall(js_text):
        normalized = re.sub(r"\$\{[^}]+\}", "<param>", raw_path)
        routes.append(normalized)
    return routes


def test_ui_assets_served_with_zero_external_cdn_links(tmp_path: Path) -> None:
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        resp_html = client.get("/")
        assert resp_html.status_code == 200
        assert "text/html" in resp_html.content_type

        resp_css = client.get("/static/app.css")
        assert resp_css.status_code == 200
        assert "text/css" in resp_css.content_type
        editor_css = client.get("/static/workspace.css")
        assert editor_css.status_code == 200
        assert "text/css" in editor_css.content_type

        resp_js = client.get("/static/app.js")
        assert resp_js.status_code == 200
        assert "javascript" in resp_js.content_type

    html_text = resp_html.data.decode("utf-8")
    css_text = (resp_css.data + editor_css.data).decode("utf-8")
    js_text = resp_js.data.decode("utf-8")

    # 严格禁止任何 CDN / 外网字体 / 外网样式脚本图片 URL
    cdn_signatures = (
        "fonts.googleapis",
        "fonts.gstatic",
        "unpkg",
        "jsdelivr",
        "cdnjs",
        "bootcdn",
        "cdn.",
    )
    for asset_name, content in (
        ("index.html", html_text),
        ("app.css", css_text),
        ("app.js", js_text),
    ):
        low = content.lower()
        for sig in cdn_signatures:
            assert sig not in low, f"{asset_name} 不应包含外网 CDN 特征: {sig}"

    assert not re.search(r"https?://", html_text, flags=re.IGNORECASE)
    assert not re.search(r"https?://", css_text, flags=re.IGNORECASE)
    assert not re.search(r"@import\s+url\(", css_text, flags=re.IGNORECASE)
    assert not re.search(r"url\(\s*['\"]?\s*https?://", css_text, flags=re.IGNORECASE)

    parser = _TagAuditParser()
    parser.feed(html_text)
    parser.close()
    assert parser.external_refs == []

    # 校验顶部栏、合并后的 3 大核心视图、默认折叠五层护栏、双拉帘子、审批控件与模型设置弹窗关键 ID
    required_ids = {
        "scene-title", "floor-control", "rail-tools", "history-actions",
        "view-options", "fit-scene", "assistant-mode", "assistant-hide", "toggle-assistant",
        "assistant-welcome", "editor-dialog", "model-button",
        "btn-backend-sim",
        "btn-backend-live",
        "port-8765",
        "port-8766",
        "port-30010",
        "port-8000",
        "badge-budget",
        "badge-token-savings",
        "btn-open-settings",
        "btn-refresh-state",
        "app-sidebar",
        "btn-sidebar-toggle",
        "sidebar-splitter",
        "tab-workspace",
        "tab-tools",
        "tab-monitor",
        "nav-approval-badge",
        "guardrail-pipeline-card",
        "guardrail-disclosure",
        "guardrail-toggle-summary",
        "layer-card-L1",
        "layer-card-L2A",
        "layer-card-L2B",
        "layer-card-L3",
        "layer-card-L4",
        "view-workspace",
        "collab-studio-pane",
        "collab-v-splitter",
        "collab-chat-pane",
        "collab-studio-summary",
        "chat-collab-toggle",
        "view-chat",
        "view-studio",
        "view-tools",
        "view-monitor",
        "chat-messages",
        "chat-approval-card",
        "btn-approve-action",
        "btn-reject-action",
        "chat-input",
        "btn-chat-send",
        "tool-search-input",
        "toolset-list",
        "btn-manual-run",
        "btn-copy-mcp-config",
        "event-source-filter",
        "btn-refresh-system-logs",
        "settings-modal",
        "setting-provider",
        "setting-base-url",
        "setting-model",
        "setting-api-key",
        "setting-temperature",
        "setting-max-rounds",
        "btn-test-settings",
        "btn-save-settings",
    }
    missing_ids = sorted(required_ids - parser.ids)
    assert not missing_ids, f"index.html 缺少必要元素 ID: {missing_ids}"
    assert parser.input_types.get("setting-api-key") == "password"
    # 消融与论文视图已按用户要求从前端界面移除
    assert "tab-ablation" not in parser.ids
    assert "view-ablation" not in parser.ids
    # 实时五层护栏默认处于折叠关闭态（<details> 初始不带 open 属性）
    assert '<details id="guardrail-disclosure" class="guardrail-disclosure">' in html_text

    required_labels = (
        "UE5 Agent Harness 桌面 AI 工作台",
        "Sim 仿真",
        "UE 5.8.4 实机",
        "8765 系统通道",
        "8766 MCP网关",
        "30010 UE Remote",
        "8000 UE MCP",
        "Token 节省 91.9%",
        "创作与 AI 协作",
        "工具演练台",
        "agy &amp; 日志监控",
        "实时五层护栏流水线",
        "L1 Schema 校验",
        "L2A RiskGate 风险",
        "L2B Budget 预算",
        "L3 Serial 串行",
        "L4 Tx + 回读Diff",
        "AI 直接改画板",
        "查询当前关卡与工具集",
        "沿 X 轴摆放 6 根 SM_Pillar 柱子",
        "删除 12 个旧资产（触发 ASK 审批）",
        "演练 PIE 期间禁存盘拦截",
        "演练静默写检测与回滚",
        "撤销上一笔事务 (Undo)",
        "批准并继续",
        "拒绝操作",
    )
    for label in required_labels:
        assert label in html_text, f"index.html 缺少必要中文标签: {label}"


def test_js_references_only_existing_workbench_api_routes(tmp_path: Path) -> None:
    js_path = STATIC_DIR / "app.js"
    assert js_path.is_file(), "app.js 尚未创建"
    js_text = js_path.read_text(encoding="utf-8")

    referenced_routes = _extract_js_workbench_routes(js_text)
    assert len(referenced_routes) >= 14, (
        f"app.js 应当覆盖完整 Workbench REST API，仅检测到 {len(referenced_routes)} 个路由引用"
    )

    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        registered_patterns = {
            re.sub(r"<[^>]+>", "<param>", rule.rule)
            for rule in app.url_map.iter_rules()
            if rule.rule.startswith("/api/workbench")
        }

    unknown = sorted(set(referenced_routes) - registered_patterns)
    assert not unknown, f"app.js 引用了未在 server.py 注册的 API 路由: {unknown}"

    # 验证必需的关键 API 路由全部被前端消费
    expected_core = {
        "/api/workbench/state",
        "/api/workbench/backend",
        "/api/workbench/events",
        "/api/workbench/chat/history",
        "/api/workbench/chat",
        "/api/workbench/chat/clear",
        "/api/workbench/approvals",
        "/api/workbench/approvals/<param>",
        "/api/workbench/tool-call",
        "/api/workbench/catalog",
        "/api/workbench/settings",
        "/api/workbench/settings/test",
        "/api/workbench/ablation",
        "/api/workbench/ablation/run",
        "/api/workbench/self-check",
        "/api/workbench/mcp-snippet",
        "/api/workbench/system-tools",
    }
    missing_core = sorted(expected_core - set(referenced_routes))
    assert not missing_core, f"app.js 未消费完整后端接口: {missing_core}"

    # 安全渲染与密钥保护约束：禁止 innerHTML 注入，且脱敏回显字段存在
    assert "innerHTML" not in js_text, "前端应使用 textContent / DOM 构造以防 XSS，禁止 innerHTML"
    assert "api_key_masked" in js_text
    assert "has_api_key" in js_text


def test_html_has_no_inline_script_syntax_issues_and_valid_utf8() -> None:
    for fname in ("index.html", "app.css", "app.js"):
        fpath = STATIC_DIR / fname
        assert fpath.is_file(), f"缺少静态资源文件: {fpath}"
        raw = fpath.read_bytes()
        text = raw.decode("utf-8")
        assert "\ufffd" not in text, f"{fname} 存在无效 UTF-8 替换字符"
        assert not re.search(r"\b(TODO|TBD|FIXME|XXX)\b", text), (
            f"{fname} 存在未清理的占位符标记"
        )

    html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'charset="UTF-8"' in html_text or 'charset="utf-8"' in html_text.lower()
    assert 'lang="zh-CN"' in html_text

    parser = _TagAuditParser()
    parser.feed(html_text)
    parser.close()
    assert parser.inline_scripts == [], "应将全部脚本放入 /static/app.js，避免内联脚本语法风险"


def test_js_approval_rejection_and_event_polling_dedup_guards() -> None:
    """校验视图 2 手动审批拒绝/重放失败判别与事件轮询并发互斥/去重护栏。"""
    js_text = (STATIC_DIR / "app.js").read_text(encoding="utf-8")

    # 1. 手动审批必须区分拒绝态、请求失败态以及 trace[0].success 真值，且不盲目弹出成功提示
    assert "APPROVAL_REJECTED" in js_text
    assert "firstTrace.success" in js_text
    assert "requestFailed" in js_text
    assert "result.success !== undefined" in js_text

    # 2. 事件轮询必须具备在途互斥、基于 ID 的去重以及服务端游标回退重置
    assert "pollInFlightPromise" in js_text
    assert "seenEventIds" in js_text
    assert "serverLastId < reqSinceId" in js_text


def test_fx_engine_and_app_icon_are_offline_and_xss_safe(tmp_path: Path) -> None:
    """校验离线视觉特效引擎 fx.js 与专属 PNG 图标的零 CDN、零 innerHTML 与可访问性。"""
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        resp_fx = client.get("/static/fx.js")
        assert resp_fx.status_code == 200
        assert "javascript" in resp_fx.content_type

        resp_icon = client.get("/static/workbench_icon.png")
        assert resp_icon.status_code == 200
        assert resp_icon.content_type == "image/png"
        assert resp_icon.data.startswith(b"\x89PNG\r\n\x1a\n")

    fx_text = resp_fx.data.decode("utf-8")
    assert "\ufffd" not in fx_text
    assert "innerHTML" not in fx_text, "fx.js 禁止使用 innerHTML，必须使用安全 DOM 构造"
    assert not re.search(r"https?://", fx_text, flags=re.IGNORECASE)
    assert not re.search(r"\b(TODO|TBD|FIXME|XXX)\b", fx_text)

    html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    for elem_id in (
        "ambient-canvas",
        "telemetry-sparkline",
        "monitor-oscilloscope",
        "command-palette",
        "appearance-popover",
    ):
        assert f'id="{elem_id}"' in html_text, f"index.html 缺少高定视觉元素 ID: {elem_id}"


def test_studio_js_and_view_are_offline_xss_safe_and_route_aligned(tmp_path: Path) -> None:
    """校验创作工坊 studio.js 与视图 DOM 的纯离线零 CDN、防 XSS、路由对齐与默认激活视图约束。"""
    with WorkbenchRuntime(tmp_path) as runtime:
        app = create_workbench_app(runtime)
        client = app.test_client()

        resp_studio = client.get("/static/studio.js")
        assert resp_studio.status_code == 200
        assert "javascript" in resp_studio.content_type
        entry = resp_studio.data.decode("utf-8")
        modules = re.findall(r'from "\./studio/(\w+\.mjs)"', entry)
        assert sorted(modules) == [
            "entity_tools.mjs", "history.mjs", "incremental.mjs", "kit_editor.mjs", "kit_gizmo.mjs",
            "objects.mjs", "proposal.mjs", "shortcuts.mjs",
            "state.mjs", "sync.mjs", "templates.mjs", "viewport3d.mjs", "visibility.mjs", "workspace.mjs",
        ]
        sources = [entry]
        for suffix in ("plan", "apply"):
            route = "/api/workbench/studio/incremental/" + suffix
            assert any(rule.rule == route and "POST" in rule.methods for rule in app.url_map.iter_rules())
            assert client.get(route).status_code == 405
        # The viewport and proposal controller load the comparison renderers transitively.
        render_modules = {"kit_scene.mjs", "solid_view.mjs", "sculpt_review.mjs", "sculpt_view.mjs"}
        for module in [*modules, *sorted(render_modules)]:
            response = client.get("/static/studio/" + module)
            assert response.status_code == 200, module
            assert response.mimetype in {"application/javascript", "text/javascript"}, module
            sources.append(response.data.decode("utf-8"))
        nested = set(re.findall(r'from "\./(\w+\.mjs)"', "\n".join(sources)))
        assert render_modules <= nested
        assert nested <= set(modules) | render_modules

        resp_html = client.get("/")
        assert resp_html.status_code == 200

        registered_patterns = {
            re.sub(r"<[^>]+>", "<param>", rule.rule)
            for rule in app.url_map.iter_rules()
            if rule.rule.startswith("/api/workbench")
        }

    studio_js_text = "\n".join(sources)
    html_text = resp_html.data.decode("utf-8")

    # 1. 静态文本安全与离线约束
    assert "\ufffd" not in studio_js_text, "studio.js 存在无效 UTF-8 替换字符"
    assert not re.search(r"\b(TODO|TBD|FIXME|XXX)\b", studio_js_text), "studio.js 存在未清理占位符"
    assert not re.search(r"https?://", studio_js_text, flags=re.IGNORECASE), "studio.js 严禁外网 URL"
    low_studio = studio_js_text.lower()
    for sig in ("fonts.googleapis", "fonts.gstatic", "unpkg", "jsdelivr", "cdnjs", "bootcdn", "cdn."):
        assert sig not in low_studio, f"studio.js 不应包含 CDN 特征: {sig}"
    for unsafe_dom in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert unsafe_dom not in studio_js_text, f"studio.js 禁止不安全 DOM 注入字面量: {unsafe_dom}"
    assert "window.prompt" not in studio_js_text and "window.confirm" not in studio_js_text, (
        "QtWebEngineView 兼容要求禁止 window.prompt / window.confirm"
    )

    # 2. REST API 路由 100% 对齐
    referenced_routes = _extract_js_workbench_routes(studio_js_text)
    assert len(set(referenced_routes)) >= 10, (
        f"studio.js 应引用至少 10 条 /api/workbench/studio/* 核心路由，当前仅 {len(set(referenced_routes))} 条"
    )
    unknown_routes = sorted(set(referenced_routes) - registered_patterns)
    assert not unknown_routes, f"studio.js 引用了未在 server.py 注册的路由: {unknown_routes}"

    expected_studio_routes = {
        "/api/workbench/studio/sculpt",
        "/api/workbench/studio/entities/<param>/versions",
        "/api/workbench/studio/entities/<param>/versions/<param>",
        "/api/workbench/studio/entities/<param>/restore",
        "/api/workbench/studio/catalog",
        "/api/workbench/studio/compile",
        "/api/workbench/studio/execute",
        "/api/workbench/studio/incremental/plan",
        "/api/workbench/studio/incremental/apply",
        "/api/workbench/studio/blocks",
        "/api/workbench/studio/blocks/<param>",
        "/api/workbench/studio/blocks/reset",
        "/api/workbench/studio/presets",
        "/api/workbench/studio/presets/<param>",
        "/api/workbench/studio/sketches",
        "/api/workbench/studio/sketches/<param>",
    }
    missing_routes = sorted(expected_studio_routes - set(referenced_routes))
    assert not missing_routes, f"studio.js 缺少核心 Studio API 路由引用: {missing_routes}"

    # 3. index.html 必需元素 ID、默认视图状态与零内联脚本检查
    parser = _TagAuditParser()
    parser.feed(html_text)
    parser.close()
    assert parser.inline_scripts == [], "index.html 不得包含内联 <script>"
    assert "workbench_studio" in parser.option_values, "监控过滤下拉缺少 workbench_studio 选项"
    assert html_text.count('<script type="module" src="/static/studio.js"></script>') == 1
    assert html_text.index("/static/studio_drafts.js") < html_text.index("/static/studio.js")

    required_studio_ids = {
        "tab-workspace",
        "view-workspace",
        "view-studio",
        "btn-studio-left-toggle",
        "btn-studio-right-toggle",
        "studio-canvas",
        "studio-canvas-toolbar",
        "studio-recipe-select",
        "studio-preset-select",
        "btn-studio-preset-save",
        "btn-studio-preset-save-as",
        "btn-studio-preset-delete",
        "studio-sample-select",
        "studio-mode-switch",
        "studio-intent-input",
        "studio-blocks-list",
        "btn-studio-block-add",
        "btn-studio-block-reset",
        "studio-sliders-panel",
        "studio-snap-toggle",
        "studio-grid-select",
        "btn-studio-undo",
        "btn-studio-redo",
        "btn-studio-clear-strokes",
        "btn-studio-clear-all",
        "btn-studio-fit",
        "studio-cursor-coords",
        "studio-preview-prompt",
        "studio-preview-python",
        "studio-preview-summary",
        "studio-ast-badge",
        "studio-token-badge",
        "studio-actor-badge",
        "studio-handoff-banner",
        "studio-incremental-panel",
        "studio-include-handoff",
        "studio-warnings-box",
        "studio-attach-png-toggle",
        "btn-studio-copy-prompt",
        "btn-studio-fill-chat",
        "btn-studio-send-chat",
        "btn-studio-execute",
        "btn-studio-save-png",
        "btn-studio-copy-png-path",
        "btn-studio-download-png",
        "studio-floor-bar",
        "studio-floor-tabs",
        "btn-studio-floor-add",
        "btn-studio-floor-add-b",
        "btn-studio-floor-del",
        "studio-floor-height",
        "studio-floor-elev",
        "studio-floor-autostack",
        "studio-floor-slab",
        "studio-onion-toggle",
        "btn-studio-copy-lower",
        "studio-floor-confirm-bar",
        "studio-custom-bar",
        "studio-custom-name-input",
        "studio-custom-color-input",
        "studio-custom-recent-chips",
        "studio-floor-scope-select",
        "studio-custom-placeholder-toggle",
        "studio-smart-custom-toggle",
        "studio-gs-slab-toggle",
        "studio-capture-angle",
        "btn-studio-capture-viewport",
        "studio-auto-capture-toggle",
        "studio-viewport-preview-card",
        "studio-viewport-thumb",
        "btn-studio-visual-review",
        "studio-orbit-row",
        "studio-orbit-frames",
        "btn-studio-capture-orbit",
        "studio-orbit-preview-card",
        "studio-orbit-thumb",
        "studio-orbit-meta",
        "btn-studio-orbit-review",
        "btn-studio-view-orbit-quad",
        "btn-studio-download-orbit-gif",
        "chat-attachment-strip",
        "btn-chat-open-studio",
        "sketch-lightbox",
        "btn-close-lightbox",
    }
    missing_ids = sorted(required_studio_ids - parser.ids)
    assert not missing_ids, f"index.html 缺少创作工坊与接线必需元素 ID: {missing_ids}"

    # 默认激活视图必须为合并后的创作与 AI 协作主工作台（view-workspace），内含画板与对话区
    assert "active" in parser.classes_by_id.get("view-workspace", set())
    assert "active" in parser.classes_by_id.get("tab-workspace", set())
    assert "studio-embedded" in parser.classes_by_id.get("view-studio", set())
    assert "chat-embedded" in parser.classes_by_id.get("view-chat", set())
    assert "is-left-collapsed" in parser.classes_by_id.get("studio-grid", set())


def test_workspace_gallery_is_an_editable_engine_sketch() -> None:
    """Compile the actual local starting scene with the same path as a user drawing."""
    from ue_harness.workbench.studio import compile_studio_bundle, normalize_sketch_document

    result = subprocess.run(
        ["node", "--input-type=module", "-e",
         'import {editorSamples} from "./studio/templates.mjs";'
         'console.log(JSON.stringify(editorSamples([{id:"existing"}])));'],
        cwd=STATIC_DIR, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", check=True, timeout=15,
    )
    gallery, blank, existing = json.loads(result.stdout)
    assert gallery["id"] == "gallery"
    assert blank["id"] == "empty" and not blank.get("primitives")
    assert existing == {"id": "existing"}
    sketch, warnings = normalize_sketch_document(gallery)
    assert not warnings
    assert {p["floor_id"] for p in sketch["primitives"]} == {"F1", "F2"}
    assert len({p["id"] for p in sketch["primitives"]}) == len(sketch["primitives"])
    compiled = compile_studio_bundle({"recipe_id": "sketch_blockout", "sketch": sketch})
    assert compiled["ast_check"]["passed"] and compiled["estimated_actor_count"] > 0


def test_all_static_assets_obey_offline_security_and_dom_id_contracts() -> None:
    """全目录静态安全红线（涵盖 studio_drafts.js / workspace.css / objects.mjs / visibility.mjs）与 DOM ID 契约校验。"""
    html_text = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    parser = _TagAuditParser()
    parser.feed(html_text)
    parser.close()

    banned_dom_patterns = (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write(",
        "new Function(",
        "window.prompt(",
        "window.confirm(",
        "window.alert(",
        "javascript:",
    )
    for asset in sorted(STATIC_DIR.rglob("*")):
        if not asset.is_file() or asset.suffix.lower() not in {".html", ".css", ".js", ".mjs"}:
            continue
        text = asset.read_text(encoding="utf-8")
        for pat in banned_dom_patterns:
            assert pat not in text, f"{asset.name} 命中禁用 DOM/危险 API: {pat}"
        if asset.suffix.lower() in {".html", ".css"}:
            assert not re.search(r"https?://", text, flags=re.IGNORECASE), f"{asset.name} 不应包含外链"

    # 校验 workspace.mjs / objects.mjs / studio_drafts.js / proposal.mjs / entity_tools.mjs 中全部 $("id") 存在于 index.html
    for rel in (
        "studio_drafts.js",
        "studio/workspace.mjs",
        "studio/objects.mjs",
        "studio/proposal.mjs",
        "studio/entity_tools.mjs",
    ):
        src = (STATIC_DIR / rel).read_text(encoding="utf-8")
        missing = sorted(
            {
                m.group(1)
                for m in re.finditer(r'\$\("([\w-]+)"\)', src)
                if m.group(1) not in parser.ids
            }
        )
        assert not missing, f"{rel} 引用了 index.html 中不存在的元素 ID: {missing}"


def test_qtwebengine_anti_flicker_flags_and_compositor_guards() -> None:
    """校验 Windows QtWebEngineView 防闪烁 Chromium 标志合并与 CSS/JS 合成层护栏。"""
    from ue_harness.workbench.desktop_shell import merge_chromium_flags

    win_default = merge_chromium_flags("", platform="win32")
    assert "--disable-direct-composition" in win_default.split()

    # 幂等且保留用户既有参数
    merged = merge_chromium_flags("--no-sandbox --disable-direct-composition", platform="win32")
    assert merged.split() == ["--no-sandbox", "--disable-direct-composition"]

    # 尊重显式开启 DirectComposition 或 keep_dcomp
    assert "--disable-direct-composition" not in merge_chromium_flags(
        "--enable-direct-composition", platform="win32"
    ).split()
    assert "--disable-direct-composition" not in merge_chromium_flags(
        "", platform="win32", keep_dcomp=True
    ).split()

    # 非 Windows 平台默认不强加 Windows DirectComposition 标志
    assert merge_chromium_flags("--no-sandbox", platform="linux") == "--no-sandbox"

    # 软件渲染兜底开关
    sw = merge_chromium_flags("--no-sandbox", platform="win32", software_render=True).split()
    assert "--disable-gpu" in sw
    assert "--disable-gpu-compositing" in sw

    # CSS / JS 防闪烁与渲染流畅度护栏约束
    css_text = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    fx_text = (STATIC_DIR / "fx.js").read_text(encoding="utf-8")
    app_text = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    studio_text = (STATIC_DIR / "studio.js").read_text(encoding="utf-8")
    assert "filter: blur(78px)" not in css_text
    assert 'html[data-qt-engine="1"]' in css_text
    assert "backdrop-filter: none" in css_text
    assert "scale(0.994)" not in css_text
    assert "content-visibility: auto" in css_text
    assert "contain: layout style paint" in css_text
    assert "data-qt-engine" in fx_text
    assert "shadowBlur" not in fx_text, "fx.js 示波器应避免每帧 Canvas shadowBlur 高斯模糊"
    assert "isStaticAmbientMode" in fx_text
    assert "IntersectionObserver" in fx_text
    assert "scheduleRenderCanvas" in studio_text
    assert "getCached3dPreviewData" in (STATIC_DIR / "studio/viewport3d.mjs").read_text(encoding="utf-8")
    assert "auditDirty" in app_text
    assert "!document.hidden" in app_text

