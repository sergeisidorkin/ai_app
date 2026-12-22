import gzip
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase


ROOT = Path(__file__).resolve().parents[1]
KEEPER = ROOT / "deploy" / "onlyoffice" / "keep_panel_closed.py"
GUID = "asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}"
OLD_GUID = "asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}"
CACHE_TAG = "imcpanelclosed4"


def write_gz(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.with_name(path.name + ".gz").write_bytes(gzip.compress(text.encode("utf-8"), mtime=0))


class KeepPanelClosedTests(SimpleTestCase):
    def run_keeper(self, ds_root: Path, cache_conf: Path) -> str:
        env = os.environ.copy()
        env["ONLYOFFICE_DS_ROOT"] = str(ds_root)
        env["ONLYOFFICE_CACHE_CONF"] = str(cache_conf)
        result = subprocess.run(
            [sys.executable, str(KEEPER)],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_document_server_10_patches_plugins_js_and_advances_the_cache_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ds_root = root / "documentserver"
            cache_conf = root / "ds-cache.conf"
            plugins = ds_root / "web-apps/apps/common/main/lib/controller/Plugins.js"
            api = ds_root / "web-apps/apps/api/documents/api.js"
            app = ds_root / "web-apps/apps/documenteditor/main/app.js"
            write_gz(
                plugins,
                "onAfterRender: function(panel, guid, isActivated) {\n"
                "    isActivated && this.openUIPlugin(guid);\n"
                "    this.openUIPlugin(guid);\n"
                "}\n",
            )
            write_gz(api, "const ver = '/10.0.0-30a598dbca82d5dbdb7f24f58718adb3';\n")
            write_gz(app, "require(['documenteditor/main/code']);\n")
            cache_conf.write_text('set $cache_tag "30a598dbca82d5dbdb7f24f58718adb3";\n', encoding="utf-8")

            self.assertEqual(self.run_keeper(ds_root, cache_conf), "reload")

            patched = plugins.read_text(encoding="utf-8")
            self.assertIn(f'isActivated && "{GUID}"!==guid && this.openUIPlugin(guid);', patched)
            self.assertIn("this.openUIPlugin(guid);", patched)
            self.assertNotIn("isActivated && this.openUIPlugin(guid);", patched)
            self.assertEqual(
                gzip.decompress(plugins.with_name("Plugins.js.gz").read_bytes()).decode("utf-8"),
                patched,
            )
            self.assertIn(f"/10.0.0-{CACHE_TAG}", api.read_text(encoding="utf-8"))
            self.assertNotIn("30a598dbca82d5dbdb7f24f58718adb3", api.read_text(encoding="utf-8"))
            self.assertEqual(cache_conf.read_text(encoding="utf-8").strip(), f'set $cache_tag "{CACHE_TAG}";')
            self.assertEqual(self.run_keeper(ds_root, cache_conf), "present")

    def test_document_server_10_rewrites_a_previous_guid_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ds_root = root / "documentserver"
            cache_conf = root / "ds-cache.conf"
            plugins = ds_root / "web-apps/apps/common/main/lib/controller/Plugins.js"
            api = ds_root / "web-apps/apps/api/documents/api.js"
            write_gz(
                plugins,
                f'isActivated && "{OLD_GUID}"!==guid && this.openUIPlugin(guid);\n',
            )
            write_gz(api, "const ver = '/10.0.0-imcpanelclosed3';\n")
            cache_conf.write_text('set $cache_tag "imcpanelclosed3";\n', encoding="utf-8")

            self.assertEqual(self.run_keeper(ds_root, cache_conf), "reload")
            patched = plugins.read_text(encoding="utf-8")
            self.assertIn(f'isActivated && "{GUID}"!==guid && this.openUIPlugin(guid);', patched)
            self.assertNotIn(OLD_GUID, patched)
            self.assertIn(f"/10.0.0-{CACHE_TAG}", api.read_text(encoding="utf-8"))

    def test_document_server_93_still_patches_the_bundled_app_js(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ds_root = root / "documentserver"
            cache_conf = root / "ds-cache.conf"
            app = ds_root / "web-apps/apps/documenteditor/main/app.js"
            api = ds_root / "web-apps/apps/api/documents/api.js"
            write_gz(app, "i&&this.openUIPlugin(e),t.pluginClose.on('click');\n")
            write_gz(api, "const ver = '/9.3.1-imcpanelclosed1';\n")
            cache_conf.write_text('set $cache_tag "imcpanelclosed1";\n', encoding="utf-8")

            self.assertEqual(self.run_keeper(ds_root, cache_conf), "reload")
            patched = app.read_text(encoding="utf-8")
            self.assertIn(f'i&&"{GUID}"!==e&&this.openUIPlugin(e),t.pluginClose.on', patched)
            self.assertIn(f"/9.3.1-{CACHE_TAG}", api.read_text(encoding="utf-8"))
            self.assertEqual(cache_conf.read_text(encoding="utf-8").strip(), f'set $cache_tag "{CACHE_TAG}";')
