import json
import subprocess
from pathlib import Path

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase, override_settings


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "onlyoffice" / "ai-panel"
PANEL_JS = PLUGIN / "scripts" / "panel.js"
IFRAME_JS = ROOT / "projects_app" / "static" / "projects_app" / "office_ai_panel.js"
INSTALL = ROOT / "deploy" / "onlyoffice" / "install-plugins.sh"
MOUNT_RO = ROOT / "deploy" / "opencode" / "mount-project-ro.sh"
CTL = ROOT / "deploy" / "opencode" / "opencode-ctl.sh"
DSH_MOUNT = ROOT / "deploy" / "dsh" / "mount-project-webdav.sh"


class OfficePluginBridgeTests(SimpleTestCase):
    def test_plugin_is_a_thin_iframe_bridge(self):
        html = (PLUGIN / "index.html").read_text(encoding="utf-8")
        script = PANEL_JS.read_text(encoding="utf-8")
        config = json.loads((PLUGIN / "config.json").read_text(encoding="utf-8"))
        self.assertIn('id="panel"', html)
        self.assertNotIn('id="prompt"', html)
        self.assertIn("/office/ai-panel-ui/", script)
        self.assertIn("capture-context", script)
        self.assertIn("GetSelectedText", script)
        self.assertIn("GetAllHeadingParagraphs", script)
        self.assertNotIn('execute("ConvertDocument"', script)
        self.assertIn("GetAllParagraphs", script)
        self.assertIn("function emptyContext()", script)
        self.assertIn("CAPTURE_TIMEOUT_MS", script)
        self.assertIn("reply(data.request_id, emptyContext())", script)
        self.assertIn("apply-edit", script)
        self.assertIn("apply-macro", script)
        self.assertNotIn("eval(Asc.scope.macroCode)", script)
        self.assertIn("new Function(source)", script)
        self.assertIn("JSON.stringify(outcome)", script)
        self.assertIn('SetAssistantTrackRevisions(true, \\"IMC Montan AI\\")', script)
        self.assertIn("asc_SetLocalTrackRevisions", script)
        self.assertNotIn('execute("StartAction"', script)
        self.assertNotIn('execute("EndAction"', script)
        self.assertIn("common.ouj = function () {}", script)
        self.assertIn("common.__imcReviewColor", script)
        self.assertNotIn("function pinPluginIcon()", script)
        self.assertIn("SetAssistantTrackRevisions", script)
        self.assertIn("InsertContent", script)
        self.assertIn("PasteText", script)
        self.assertEqual(config["guid"], "asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}")
        self.assertNotEqual(config["guid"], "asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}")
        self.assertNotEqual(config["guid"], "asc.{A91C4E70-2B58-4F16-8D3A-6E0F9C1B7A42}")
        self.assertNotEqual(config["guid"], "asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}")
        self.assertNotEqual(config["guid"], "asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}")
        self.assertNotEqual(config["guid"], "asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}")
        self.assertEqual(
            config["variations"][0]["icons"],
            "resources/%theme-type%(light|dark)/icon%scale%(default).png",
        )
        self.assertTrue((PLUGIN / "resources" / "dark" / "icon.png").is_file())
        self.assertTrue((PLUGIN / "resources" / "light" / "icon.png").is_file())
        self.assertIn("documentCallbackUrl", script)
        self.assertIn("parent.location.href", script)
        self.assertIn('pushUnique(urls, "/f/" + String(data.fileId))', script)
        self.assertIn("jwtPayload", script)
        self.assertIn('new TextDecoder("utf-8")', script)

    def test_plugin_recalculates_after_document_edits(self):
        script = PANEL_JS.read_text(encoding="utf-8")
        self.assertIn("function callOffice(fn, recalculate, timeoutMs)", script)
        self.assertIn(
            "window.Asc.plugin.callCommand(fn, false, recalculate === true, function (value) {",
            script,
        )
        self.assertNotIn("callCommand(fn, false, false, function (value)", script)
        self.assertIn("return JSON.stringify(outcome);", script)
        self.assertIn("var command = callOffice(commandFn, true);", script)
        self.assertIn("doc.SearchAndReplace({ search: Asc.scope.aiSelection, replace: Asc.scope.aiEdit });\n          }\n        }, true)", script)
        self.assertIn("doc.InsertContent([paragraph]);\n        }, true)", script)
        self.assertIn("if (doc.SetAssistantTrackRevisions) doc.SetAssistantTrackRevisions(true);\n        }, true)", script)
        self.assertIn("return callOffice(function () {\n      var doc = Api.GetDocument();", script)
        self.assertIn("}, false, COMMAND_TIMEOUT_MS);", script)

    def test_capture_survives_editor_failures_and_still_replies(self):
        script = ROOT / "projects_app" / "test_office_plugin_capture.js"
        result = subprocess.run(
            ["node", str(script)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("reads paragraphs ok", result.stdout)
        self.assertIn("hung command still replies ok", result.stdout)

    def test_send_waits_for_a_model_switch_without_spinning(self):
        script = ROOT / "projects_app" / "test_office_ai_await_model.js"
        result = subprocess.run(
            ["node", str(script)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("idle model chain resolves ok", result.stdout)
        self.assertIn("pending model chain waits ok", result.stdout)
        self.assertIn("replaced model chain waits ok", result.stdout)

    def test_macro_runs_when_document_server_allows_eval_only_once(self):
        script = ROOT / "projects_app" / "test_office_plugin_macro.js"
        result = subprocess.run(
            ["node", str(script)],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("inserts paragraph ok", result.stdout)
        self.assertIn("defines missing oDoc ok", result.stdout)
        self.assertIn("returns final expression ok", result.stdout)
        self.assertIn("reports macro error ok", result.stdout)

    def test_post_message_origin_checks(self):
        plugin = PANEL_JS.read_text(encoding="utf-8")
        iframe = IFRAME_JS.read_text(encoding="utf-8")
        config = json.loads((PLUGIN / "config.json").read_text(encoding="utf-8"))
        self.assertIn("function allowedOrigin(origin)", plugin)
        self.assertIn("return origin === BRIDGE;", plugin)
        self.assertIn("if (!allowedOrigin(event.origin)) return;", plugin)
        self.assertIn('target.postMessage(payload, BRIDGE);', plugin)
        self.assertNotIn('postMessage(payload, "*")', plugin)
        self.assertIn("function allowedOrigin(origin)", iframe)
        self.assertIn("/office/ai/heartbeat/", iframe)
        self.assertIn('askParent("capture-context")', iframe)
        self.assertIn("/office/ai/turns/", iframe)
        self.assertIn("function recoverTurn(", iframe)
        self.assertIn("function keepLongerAnswer(", iframe)
        self.assertIn("payload.status === \"done\" && payload.answer", iframe)
        self.assertIn("event.replace ? (event.text || \"\")", iframe)
        self.assertIn('method: "GET"', iframe)
        self.assertIn("/office/ai/turns/\" + state.turnId + \"/", iframe)
        self.assertIn("/office/ai/ready/", iframe)
        self.assertIn("/office/ai/models/", iframe)
        self.assertIn("/office/ai/models/select/", iframe)
        self.assertIn("office-ai-user", iframe)
        self.assertIn("connectConsole", iframe)
        self.assertIn("api.parse", iframe)
        self.assertIn("DOMPurify.sanitize", iframe)
        self.assertIn('event.type === "reasoning"', iframe)
        self.assertIn("Мысль", iframe)
        self.assertIn("addUserMessage(prompt)", iframe)
        self.assertIn("Думаю", iframe)
        self.assertIn("modelIconNode", iframe)
        self.assertIn("OFFICE_AI_ICONS", iframe)
        self.assertIn('return "glyph"', iframe)
        self.assertIn("shownVariant", iframe)
        self.assertIn("XHigh", iframe)
        self.assertIn("office-ai-model-catalog", iframe)
        self.assertIn('setStatus("Модель: " + modelTitle(state.model, nextVariant));', iframe)
        self.assertIn("event.stopPropagation();", iframe)
        self.assertIn('button.classList.toggle("ready", Boolean(prompt));', iframe)
        self.assertIn('sendIcon.toggleAttribute("hidden", true);', iframe)
        self.assertIn('stopIcon.toggleAttribute("hidden", false);', iframe)
        icons = (ROOT / "projects_app" / "static" / "projects_app" / "office_ai_icons.js").read_text(encoding="utf-8")
        self.assertIn("M8 3.73047", icons)
        self.assertNotIn("caret", iframe)
        self.assertIn("stopTurn", iframe)
        self.assertIn("setConsoleSession", iframe)
        self.assertIn("/ai-console/?next=", iframe)
        self.assertIn("office-ai-console-url", iframe)
        self.assertIn('byId("console-link").hidden = true', iframe)
        self.assertIn("plugin-console", plugin)
        self.assertIn("plugin-close", plugin)
        self.assertIn("btn-unpin", plugin)
        self.assertIn("office-ai-console-url", plugin)
        self.assertEqual(config["name"], "IMC AI")
        self.assertEqual(config["nameTranslations"]["ru"], "IMC AI")
        self.assertIn('label.textContent = "IMC Montan AI"', plugin)
        self.assertIn('label.style.paddingLeft = "4px"', plugin)
        self.assertIn("frames[i].contentWindow === window", plugin)
        self.assertNotIn("Подключить", iframe)
        self.assertNotIn("window.open", iframe)
        self.assertIn('new TextDecoder("utf-8")', iframe)
        self.assertIn("if (!allowedOrigin(event.origin)) return;", iframe)
        self.assertIn("window.parent.postMessage(payload, origin);", iframe)
        self.assertNotIn('postMessage(payload, "*")', iframe)
        self.assertNotIn('postMessage({ type: "office-ai-capture-context" }, "*")', iframe)

    def test_install_plugins_packages_the_panel_and_drops_the_old_guid(self):
        script = INSTALL.read_text(encoding="utf-8")
        self.assertIn('for src in "$REPO_DIR"/onlyoffice/*/;', script)
        self.assertIn("gzip -c -n", script)
        self.assertIn("scripts/*.js", script)
        self.assertIn("asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}", script)
        self.assertIn("asc.{A91C4E70-2B58-4F16-8D3A-6E0F9C1B7A42}", script)
        self.assertIn("asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}", script)
        self.assertIn("asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}", script)
        self.assertIn("asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}", script)
        self.assertIn("asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}", script)
        self.assertIn("deploy/onlyoffice/keep_panel_closed.py", script)
        keeper = (ROOT / "deploy" / "onlyoffice" / "keep_panel_closed.py").read_text(encoding="utf-8")
        self.assertIn("asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}", keeper)
        self.assertIn("asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}", keeper)
        self.assertIn("asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}", keeper)
        self.assertIn("asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}", keeper)
        self.assertIn("PREVIOUS_GUIDS", keeper)
        self.assertIn('!==e&&this.openUIPlugin(e)', keeper)
        self.assertIn("apps/api/documents/api.js", keeper)
        self.assertIn("apps/common/main/lib/controller/Plugins.js", keeper)
        self.assertIn("isActivated && this.openUIPlugin(guid);", keeper)
        self.assertIn('CACHE_TAG = "imcpanelclosed5"', keeper)
        self.assertNotIn('CACHE_TAG = "imcpanelclosed4"', keeper)
        self.assertIn('print("skipped")', keeper)
        self.assertIn("sdkjs-plugins/$OLD_PROJECT_GUID", script)
        self.assertIn('"$guid" == "$OLD_PROJECT_GUID"', script)
        self.assertIn('basename "$src"', script)
        self.assertNotIn(
            'if [[ "$installed_guids" != *" $OLD_PROJECT_GUID "* ]]; then',
            script,
        )
        self.assertTrue((PLUGIN / "config.json").is_file())
        self.assertTrue(PANEL_JS.is_file())

    def test_personal_consoles_keep_read_only_davfs_and_dsh_mount_is_unchanged(self):
        mount = MOUNT_RO.read_text(encoding="utf-8")
        ctl = CTL.read_text(encoding="utf-8")
        dsh = DSH_MOUNT.read_text(encoding="utf-8")
        self.assertIn(",ro,uid=1000,gid=1000,dir_mode=550,file_mode=440", mount)
        self.assertIn("remount,ro", mount)
        self.assertIn(':/projects/${bind_name}:ro"', ctl)
        self.assertNotIn("mount-project-webdav.sh", ctl)
        self.assertNotIn(",ro,uid=1000", dsh)
        self.assertIn("dir_mode=750,file_mode=640", dsh)


@override_settings(OFFICE_DSH_PLUGIN_ORIGINS=["https://office.imcmontanai.ru"])
class OfficePluginPanelCspTests(TestCase):
    def test_panel_ui_csp_allows_only_known_plugin_origins(self):
        staff = User.objects.create_user("plugin-staff", password="secret", is_staff=True)
        self.client.force_login(staff)
        page = self.client.get("/office/ai-panel-ui/")
        self.assertEqual(page.status_code, 200)
        csp = page["Content-Security-Policy"]
        self.assertIn("frame-ancestors", csp)
        self.assertIn("'self'", csp)
        self.assertIn("https://office.imcmontanai.ru", csp)
        self.assertIn("https://cloud.imcmontanai.ru", csp)
        self.assertNotIn("*", csp)
        self.assertContains(page, "office-ai-user")
        self.assertContains(page, 'aria-label="Отправить"')
        self.assertContains(page, "projects_app/vendor/marked.umd.js")
        self.assertContains(page, "projects_app/vendor/purify.min.js")
        self.assertNotContains(page, "Подключить")
        self.assertNotContains(page, "Сократить")
        self.assertNotContains(page, "Сверить с исходными данными")
        self.assertNotContains(page, "Сверить цифры")
        self.assertNotContains(page, "Перевести")
        self.assertNotContains(page, "Вставить с рецензированием")
        self.assertNotContains(page, "Заменить выделение")
        self.assertNotContains(page, "Вставить ниже")
        self.assertNotContains(page, ">Стоп<")
