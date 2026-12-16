import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from django.test import SimpleTestCase

from projects_app.local_dsh_mount import LocalMountError, mount_local_project


class _WebdavHandler(BaseHTTPRequestHandler):
    def do_PROPFIND(self):
        path = self.path.split("?", 1)[0]
        if path.endswith("/note.txt"):
            self.send_error(404)
            return
        body = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:">
  <d:response><d:href>{path}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop></d:propstat></d:response>
  <d:response><d:href>{path}/note.txt</d:href><d:propstat><d:prop><d:resourcetype/></d:prop></d:propstat></d:response>
</d:multistatus>
""".format(path=path).encode()
        self.send_response(207)
        self.send_header("Content-Type", "application/xml")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        body = b"local-note"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


class LocalDshMountTests(SimpleTestCase):
    def test_disk_copy_fills_the_token_directory(self):
        token = "a" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "03 Проекты" / "2026" / "Проект"
            (source / "01 Документы").mkdir(parents=True)
            (source / "01 Документы" / "readme.txt").write_text("готов", encoding="utf-8")
            cwd = mount_local_project(token, "/03 Проекты/2026/Проект")
        copied = paths["mounts"] / token / "01 Документы" / "readme.txt"
        self.assertEqual(cwd, f"/mnt/dsh-projects/{token}")
        self.assertEqual(copied.read_text(encoding="utf-8"), "готов")

    def test_repeat_mount_keeps_dsh_edits_and_picks_up_cloud_files(self):
        token = "e" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "readme.txt").write_text("old", encoding="utf-8")
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token
            (dest / "readme.txt").write_text("edited", encoding="utf-8")
            (dest / "from-dsh.txt").write_text("created", encoding="utf-8")
            (source / "from-cloud.txt").write_text("cloud", encoding="utf-8")
            mount_local_project(token, "/Projects")

        self.assertEqual((dest / "readme.txt").read_text(encoding="utf-8"), "edited")
        self.assertEqual((dest / "from-dsh.txt").read_text(encoding="utf-8"), "created")
        self.assertEqual((dest / "from-cloud.txt").read_text(encoding="utf-8"), "cloud")
        self.assertEqual((source / "readme.txt").read_text(encoding="utf-8"), "edited")
        self.assertEqual((source / "from-dsh.txt").read_text(encoding="utf-8"), "created")

    def test_cloud_only_edit_is_not_replaced_by_the_old_assistant_copy(self):
        token = "f" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "readme.txt").write_text("old", encoding="utf-8")
            mount_local_project(token, "/Projects")
            (source / "readme.txt").write_text("cloud-edit", encoding="utf-8")
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token

        self.assertEqual((source / "readme.txt").read_text(encoding="utf-8"), "cloud-edit")
        self.assertEqual((dest / "readme.txt").read_text(encoding="utf-8"), "cloud-edit")

    def test_cloud_deletion_is_not_restored_from_the_old_assistant_copy(self):
        token = "1" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "keep.txt").write_text("keep", encoding="utf-8")
            (source / "drop.txt").write_text("drop", encoding="utf-8")
            mount_local_project(token, "/Projects")
            (source / "drop.txt").unlink()
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token

        self.assertFalse((source / "drop.txt").exists())
        self.assertFalse((dest / "drop.txt").exists())
        self.assertEqual((dest / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_both_sides_changed_keeps_cloud_and_reports_the_conflict(self):
        token = "2" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "readme.txt").write_text("old", encoding="utf-8")
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token
            (dest / "readme.txt").write_text("assistant", encoding="utf-8")
            (source / "readme.txt").write_text("cloud", encoding="utf-8")
            with self.assertRaises(LocalMountError) as caught:
                mount_local_project(token, "/Projects")

        self.assertIn("readme.txt", str(caught.exception))
        self.assertIn("конфликт DSH", str(caught.exception))
        self.assertEqual((source / "readme.txt").read_text(encoding="utf-8"), "cloud")
        self.assertEqual((dest / "readme.txt").read_text(encoding="utf-8"), "cloud")
        self.assertEqual((source / "readme (конфликт DSH).txt").read_text(encoding="utf-8"), "assistant")
        self.assertEqual((dest / "readme (конфликт DSH).txt").read_text(encoding="utf-8"), "assistant")
        self.assertIn("readme.txt", (dest / "КОНФЛИКТ.txt").read_text(encoding="utf-8"))

    def test_conflict_report_does_not_replace_an_existing_document(self):
        token = "3" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "readme.txt").write_text("old", encoding="utf-8")
            (source / "КОНФЛИКТ.txt").write_text("заметки пользователя", encoding="utf-8")
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token
            (dest / "readme.txt").write_text("assistant", encoding="utf-8")
            (source / "readme.txt").write_text("cloud", encoding="utf-8")
            with self.assertRaises(LocalMountError):
                mount_local_project(token, "/Projects")

        self.assertEqual((source / "КОНФЛИКТ.txt").read_text(encoding="utf-8"), "заметки пользователя")
        self.assertEqual((dest / "КОНФЛИКТ.txt").read_text(encoding="utf-8"), "заметки пользователя")
        self.assertIn("readme.txt", (source / "КОНФЛИКТ (2).txt").read_text(encoding="utf-8"))

    def test_conflict_copy_does_not_take_a_pending_assistant_filename(self):
        token = "4" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "README").write_text("old", encoding="utf-8")
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token
            (dest / "README").write_text("assistant-readme", encoding="utf-8")
            (dest / "README (конфликт DSH)").write_text("assistant-note", encoding="utf-8")
            (source / "README").write_text("cloud-readme", encoding="utf-8")
            with self.assertRaises(LocalMountError):
                mount_local_project(token, "/Projects")

        self.assertEqual((source / "README").read_text(encoding="utf-8"), "cloud-readme")
        self.assertEqual((source / "README (конфликт DSH)").read_text(encoding="utf-8"), "assistant-note")
        self.assertEqual((source / "README (конфликт DSH 2)").read_text(encoding="utf-8"), "assistant-readme")
        self.assertEqual((dest / "README (конфликт DSH)").read_text(encoding="utf-8"), "assistant-note")
        self.assertEqual((dest / "README (конфликт DSH 2)").read_text(encoding="utf-8"), "assistant-readme")

    def test_conflict_copy_survives_a_pending_delete_of_the_same_name(self):
        token = "5" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "README").write_text("old", encoding="utf-8")
            (source / "README (конфликт DSH)").write_text("old-note", encoding="utf-8")
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token
            (dest / "README").write_text("assistant-readme", encoding="utf-8")
            (dest / "README (конфликт DSH)").unlink()
            (source / "README").write_text("cloud-readme", encoding="utf-8")
            with self.assertRaises(LocalMountError):
                mount_local_project(token, "/Projects")

        self.assertEqual((source / "README").read_text(encoding="utf-8"), "cloud-readme")
        self.assertFalse((source / "README (конфликт DSH)").exists())
        self.assertEqual((source / "README (конфликт DSH 2)").read_text(encoding="utf-8"), "assistant-readme")
        self.assertFalse((dest / "README (конфликт DSH)").exists())
        self.assertEqual((dest / "README (конфликт DSH 2)").read_text(encoding="utf-8"), "assistant-readme")

    def test_conflict_copy_does_not_enter_an_existing_directory_or_symlink(self):
        token = "6" * 32
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "README").write_text("old", encoding="utf-8")
            nested = source / "README (конфликт DSH)"
            nested.mkdir()
            (nested / "README").write_text("inside-dir", encoding="utf-8")
            (source / "other.txt").write_text("other", encoding="utf-8")
            (source / "NOTE (конфликт DSH)").symlink_to("other.txt")
            (source / "NOTE").write_text("old-note", encoding="utf-8")
            mount_local_project(token, "/Projects")
            dest = paths["mounts"] / token
            (dest / "README").write_text("assistant-readme", encoding="utf-8")
            (dest / "NOTE").write_text("assistant-note", encoding="utf-8")
            (source / "README").write_text("cloud-readme", encoding="utf-8")
            (source / "NOTE").write_text("cloud-note", encoding="utf-8")
            with self.assertRaises(LocalMountError):
                mount_local_project(token, "/Projects")

        self.assertEqual((source / "README (конфликт DSH)" / "README").read_text(encoding="utf-8"), "inside-dir")
        self.assertEqual((source / "README (конфликт DSH 2)").read_text(encoding="utf-8"), "assistant-readme")
        self.assertEqual((source / "other.txt").read_text(encoding="utf-8"), "other")
        self.assertTrue((source / "NOTE (конфликт DSH)").is_symlink())
        self.assertEqual((source / "NOTE (конфликт DSH 2)").read_text(encoding="utf-8"), "assistant-note")
        self.assertEqual((dest / "README (конфликт DSH)" / "README").read_text(encoding="utf-8"), "inside-dir")
        self.assertEqual((dest / "other.txt").read_text(encoding="utf-8"), "other")

    def test_missing_disk_folder_downloads_only_from_loopback(self):
        token = "b" * 32
        server = ThreadingHTTPServer(("127.0.0.1", 0), _WebdavHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        with self.settings_env(base_url=f"http://127.0.0.1:{port}", password="secret") as paths:
            cwd = mount_local_project(token, "/Projects/Alpha")
        self.assertEqual(cwd, f"/mnt/dsh-projects/{token}")
        self.assertEqual((paths["mounts"] / token / "note.txt").read_bytes(), b"local-note")

    def test_remote_nextcloud_is_not_contacted(self):
        token = "c" * 32
        with self.settings_env(base_url="https://cloud.imcmontanai.ru", password="secret"):
            with self.assertRaises(LocalMountError) as caught:
                mount_local_project(token, "/Projects/Alpha")
        self.assertIn("127.0.0.1", str(caught.exception))

    def test_shell_wrapper_prints_the_container_cwd(self):
        token = "d" * 32
        script = Path(__file__).resolve().parents[1] / "deploy" / "dsh" / "mount-project-local.sh"
        with self.settings_env() as paths:
            source = paths["data"] / "admin" / "files" / "Projects"
            source.mkdir(parents=True)
            (source / "marker.txt").write_text("ok", encoding="utf-8")
            completed = subprocess.run(
                [str(script), "mount", token, "/Projects"],
                check=False,
                capture_output=True,
                text=True,
                env=os.environ.copy(),
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(f"CONTAINER_CWD=/mnt/dsh-projects/{token}", completed.stdout)
        self.assertEqual((paths["mounts"] / token / "marker.txt").read_text(encoding="utf-8"), "ok")

    def settings_env(self, *, base_url="", password=""):
        return _Env(
            self,
            base_url=base_url,
            password=password,
        )


class _Env:
    def __init__(self, test, *, base_url, password):
        self.test = test
        self.base_url = base_url
        self.password = password
        self.previous = {}

    def __enter__(self):
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.test.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        data = root / "data"
        mounts = root / "mounts"
        data.mkdir()
        mounts.mkdir()
        values = {
            "NEXTCLOUD_PROVISIONING_USERNAME": "admin",
            "NEXTCLOUD_PROVISIONING_TOKEN": self.password,
            "NEXTCLOUD_BASE_URL": self.base_url,
            "NEXTCLOUD_INTERNAL_BASE_URL": self.base_url,
            "NEXTCLOUD_PROVISIONING_BASE_URL": self.base_url,
            "NEXTCLOUD_LOCAL_DATA_DIR": str(data),
            "DSH_PROJECT_MOUNTS_HOST": str(mounts),
        }
        for key, value in values.items():
            self.previous[key] = os.environ.get(key)
            os.environ[key] = value
        return {"data": data, "mounts": mounts}

    def __exit__(self, exc_type, exc, tb):
        for key, value in self.previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False
