import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from django.test import SimpleTestCase

from projects_app.local_opencode_mount import mount_local_project_ro


ROOT = Path(__file__).resolve().parents[1]


class LocalOpenCodeStandTests(SimpleTestCase):
    def test_production_defaults_stay_on_opt_davfs_and_root(self):
        base = (ROOT / "settings" / "base.py").read_text(encoding="utf-8")
        prod = (ROOT / "settings" / "prod.py").read_text(encoding="utf-8")
        local = (ROOT / "settings" / "local.py").read_text(encoding="utf-8")
        ctl = (ROOT / "deploy" / "opencode" / "opencode-ctl.sh").read_text(encoding="utf-8")
        mount = (ROOT / "deploy" / "opencode" / "mount-project-ro.sh").read_text(encoding="utf-8")
        compose = (ROOT / "deploy" / "nextcloud-mcp" / "docker-compose.yml").read_text(encoding="utf-8")
        dockerfile = (ROOT / "deploy" / "opencode" / "Dockerfile").read_text(encoding="utf-8")

        self.assertIn('default="/opt/opencode/opencode-ctl.sh"', base)
        self.assertIn("AI_CONSOLE_CTL_SUDO = env.bool(\"AI_CONSOLE_CTL_SUDO\", default=True)", base)
        self.assertNotIn("opencode-ctl-local.sh", prod)
        self.assertIn("opencode-ctl-local.sh", local)
        self.assertIn("AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK = env.bool(\"AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK\", default=False)", base)
        self.assertIn("AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK = True", local)
        self.assertNotIn("AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK = True", prod)
        self.assertIn("opencode-ctl.sh must run as root", ctl)
        self.assertIn("opencode-publish outbound firewall is missing", ctl)
        self.assertIn('ROOT_DIR="${OPENCODE_ROOT:-/opt/opencode}"', ctl)
        self.assertIn("OPENCODE_LOCAL cannot be used with /opt/opencode", ctl)
        self.assertIn('CONTAINER_USER="1000:1000"', ctl)
        self.assertIn('--user "$CONTAINER_USER"', ctl)
        self.assertIn('${mounts[@]+"${mounts[@]}"}', ctl)
        self.assertIn("mount-project-ro.sh must run as root", mount)
        self.assertIn("mount.davfs", mount)
        self.assertIn("unix:///run/ai_app/ai_app.sock", compose)
        self.assertIn("opencode-linux-x64.tar.gz", dockerfile)
        self.assertNotIn("opencode-linux-arm64.tar.gz", dockerfile)

    def test_local_helpers_do_not_replace_production_scripts(self):
        local_ctl = (ROOT / "deploy" / "opencode" / "opencode-ctl-local.sh").read_text(encoding="utf-8")
        local_mount = (ROOT / "deploy" / "opencode" / "mount-project-local-ro.sh").read_text(encoding="utf-8")
        local_compose = (ROOT / "deploy" / "nextcloud-mcp" / "docker-compose.local.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("OPENCODE_LOCAL=1", local_ctl)
        self.assertIn("mount-project-local-ro.sh", local_ctl)
        ctl = (ROOT / "deploy" / "opencode" / "opencode-ctl.sh").read_text(encoding="utf-8")
        self.assertIn('CONTAINER_USER="$(id -u):$(id -g)"', ctl)
        files_py = (ROOT / "deploy" / "opencode" / "write-user-files.py").read_text(encoding="utf-8")
        live_py = (ROOT / "deploy" / "opencode" / "write-live-context.py").read_text(encoding="utf-8")
        self.assertIn("return 1000, 1000", files_py)
        self.assertIn("return 1000, 1000", live_py)
        self.assertIn('os.environ.get("OPENCODE_LOCAL") == "1"', files_py)
        self.assertIn('os.environ.get("OPENCODE_LOCAL") == "1"', live_py)
        self.assertIn("projects_app.local_opencode_mount", local_mount)
        self.assertIn("host.docker.internal:8000", local_compose)
        self.assertNotIn("unix:///run/ai_app/ai_app.sock", local_compose)
        local_opencode = (ROOT / "scripts" / "dev_opencode_up.sh").read_text(encoding="utf-8")
        self.assertIn(".imc-opencode.sha256", local_opencode)
        self.assertIn("branding", local_opencode)
        self.assertIn("docker build -t imc-opencode:2.6.4", local_opencode)
        self.assertIn("dev_openrouter_up.sh", local_opencode)
        self.assertIn("llm-relay-dev.imcmontanai.ru/api/v1", local_opencode)
        self.assertNotIn("https://llm-relay.imcmontanai.ru/api/v1", local_opencode)
        local_openrouter = (ROOT / "scripts" / "dev_openrouter_up.sh").read_text(encoding="utf-8")
        self.assertIn("ai-app-litellm-local", local_openrouter)
        self.assertIn("llm-relay-dev.imcmontanai.ru/api/v1", local_openrouter)
        self.assertIn("LITELLM_BASE_URL", local_openrouter)
        self.assertIn("refresh_local_console_litellm", local_openrouter)
        self.assertIn("http://127.0.0.1:${HOST_PORT}", local_openrouter)
        self.assertNotIn("https://llm-relay.imcmontanai.ru/api/v1", local_openrouter)
        production_template = (ROOT / "deploy" / "opencode" / "opencode.json.template").read_text(
            encoding="utf-8"
        )
        self.assertIn("corporate-gateway/Qwen/Qwen3.5-27B", production_template)
        self.assertIn("local_container_reusable", ctl)
        self.assertIn("docker image inspect -f '{{.Id}}'", ctl)
        self.assertIn('"$container_image" == "$current_image"', ctl)
        self.assertIn("wait_for_model", ctl)
        self.assertIn('if [[ "$LOCAL_MODE" == "1" ]]; then', ctl)
        local_office = (ROOT / "scripts" / "dev_onlyoffice_up.sh").read_text(encoding="utf-8")
        self.assertIn("asc.{76BFD3AA-37B7-42A1-86FA-9E498CCE77ED}", local_office)
        self.assertIn("asc.{F2E7AA41-F752-4D36-9835-9D6E241D5E3A}", local_office)
        self.assertIn("IMC AI autostart", local_office)
        self.assertIn("deploy/onlyoffice/keep_panel_closed.py", local_office)
        keeper = (ROOT / "deploy" / "onlyoffice" / "keep_panel_closed.py").read_text(encoding="utf-8")
        self.assertIn('CACHE_TAG = "imcpanelclosed5"', keeper)
        self.assertIn("Plugins.js", keeper)
        self.assertIn("asc.{ADFE07B7-958A-49BC-AED4-23996DFBD36B}", local_office)
        self.assertIn("asc.{B7E21C90-4A58-4D3F-8E16-9C0A5F2B7D41}", local_office)
        self.assertIn("asc.{A91C4E70-2B58-4F16-8D3A-6E0F9C1B7A42}", local_office)
        self.assertIn("asc.{7C2E9A14-6B08-4D55-9F31-0A8E5C47D2B1}", local_office)
        local_mcp = (ROOT / "scripts" / "dev_nextcloud_mcp_up.sh").read_text(encoding="utf-8")
        self.assertIn("app:install oidc", local_mcp)
        self.assertIn("app:install user_oidc", local_mcp)
        self.assertIn('"oidc:create", "nextcloud-mcp"', local_mcp)

    def test_local_mode_refuses_production_root(self):
        ctl = ROOT / "deploy" / "opencode" / "opencode-ctl.sh"
        env = {**os.environ, "OPENCODE_LOCAL": "1", "OPENCODE_ROOT": "/opt/opencode"}
        result = subprocess.run(
            ["bash", str(ctl), "status", "1"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("OPENCODE_LOCAL cannot be used with /opt/opencode", result.stderr)

    def test_local_user_files_match_developer_uid(self):
        helper = ROOT / "deploy" / "opencode" / "write-user-files.py"
        template = ROOT / "deploy" / "opencode" / "opencode.json.template"
        with tempfile.TemporaryDirectory() as raw:
            dest = Path(raw) / "users" / "u-7"
            payload = json.dumps(
                {
                    "opencode_password": "container-secret",
                    "litellm_virtual_key": "sk-virtual-test",
                    "projects": [],
                }
            )
            env = {**os.environ, "OPENCODE_LOCAL": "1"}
            result = subprocess.run(
                [sys.executable, str(helper), "write", str(dest), "3", str(template)],
                input=payload,
                check=False,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(dest.stat().st_uid, os.getuid())
            self.assertEqual((dest / "config").stat().st_uid, os.getuid())
            config = dest / "config" / "opencode.json"
            runtime = dest / "runtime.env"
            self.assertEqual(config.stat().st_uid, os.getuid())
            self.assertEqual(runtime.stat().st_uid, os.getuid())
            self.assertEqual(config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o700)
            self.assertNotIn("container-secret", result.stdout)
            self.assertNotIn("sk-virtual-test", result.stdout)

    def test_local_live_context_matches_developer_uid(self):
        helper = ROOT / "deploy" / "opencode" / "write-live-context.py"
        with tempfile.TemporaryDirectory() as raw:
            live = Path(raw) / "live-context"
            live.mkdir()
            env = {**os.environ, "OPENCODE_LOCAL": "1"}
            result = subprocess.run(
                [sys.executable, str(helper), str(live), "a" * 64],
                input=b"snapshot",
                check=False,
                capture_output=True,
                env=env,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            written = live / (("a" * 64) + ".md")
            self.assertEqual(written.stat().st_uid, os.getuid())
            self.assertEqual(written.read_bytes(), b"snapshot")

    def test_dev_opencode_up_fills_empty_env_entries(self):
        script = (ROOT / "scripts" / "dev_opencode_up.sh").read_text(encoding="utf-8")
        start = script.index("upsert_env_value()")
        end = script.index("\nif [[ -z \"${LITELLM_MASTER_KEY:-}\" ]]", start)
        helper = script[start:end]
        with tempfile.TemporaryDirectory() as raw:
            env_file = Path(raw) / ".env.dev"
            env_file.write_text(
                "KEEP_ME=1\nMCP_GUARD_INTERNAL_TOKEN=\nLITELLM_MASTER_KEY=\n",
                encoding="utf-8",
            )
            filled = Path(raw) / ".env.filled"
            filled.write_text(
                "MCP_GUARD_INTERNAL_TOKEN=already-set\nLITELLM_MASTER_KEY=keep-master\n",
                encoding="utf-8",
            )
            missing = Path(raw) / ".env.missing"
            missing.write_text("KEEP_ME=1\n", encoding="utf-8")
            command = helper + """
upsert_env_value "$1" MCP_GUARD_INTERNAL_TOKEN generated-token
upsert_env_value "$1" LITELLM_MASTER_KEY generated-master
upsert_env_value "$2" MCP_GUARD_INTERNAL_TOKEN generated-token
upsert_env_value "$2" LITELLM_MASTER_KEY generated-master
upsert_env_value "$3" MCP_GUARD_INTERNAL_TOKEN generated-token
upsert_env_value "$3" LITELLM_MASTER_KEY generated-master
"""
            result = subprocess.run(
                ["bash", "-c", command, "upsert-test", str(env_file), str(filled), str(missing)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            empty_text = env_file.read_text(encoding="utf-8")
            self.assertIn("MCP_GUARD_INTERNAL_TOKEN=generated-token\n", empty_text)
            self.assertIn("LITELLM_MASTER_KEY=generated-master\n", empty_text)
            self.assertIn("KEEP_ME=1\n", empty_text)
            filled_text = filled.read_text(encoding="utf-8")
            self.assertIn("MCP_GUARD_INTERNAL_TOKEN=already-set\n", filled_text)
            self.assertIn("LITELLM_MASTER_KEY=keep-master\n", filled_text)
            self.assertNotIn("generated-token", filled_text)
            missing_text = missing.read_text(encoding="utf-8")
            self.assertIn("MCP_GUARD_INTERNAL_TOKEN=generated-token\n", missing_text)
            self.assertIn("LITELLM_MASTER_KEY=generated-master\n", missing_text)

    def test_local_mount_copies_project_files_read_only(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            source = root / "data" / "admin" / "files" / "Projects" / "Demo"
            source.mkdir(parents=True)
            (source / "readme.txt").write_text("project-file", encoding="utf-8")
            mounts = root / "mounts"
            env = {
                "NEXTCLOUD_PROVISIONING_USERNAME": "admin",
                "NEXTCLOUD_LOCAL_DATA_DIR": str(root / "data"),
                "OPENCODE_PROJECT_MOUNTS_HOST": str(mounts),
            }
            old = {key: os.environ.get(key) for key in env}
            os.environ.update(env)
            try:
                host_mount = mount_local_project_ro("12", "/Projects/Demo")
            finally:
                for key, value in old.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            copied = Path(host_mount) / "readme.txt"
            self.assertEqual(copied.read_text(encoding="utf-8"), "project-file")
            self.assertFalse(copied.stat().st_mode & 0o222)
            self.assertEqual((source / "readme.txt").read_text(encoding="utf-8"), "project-file")

    def test_console_proxy_does_not_keep_handoff_upstream_on_keep_alive(self):
        django_home = b"DJANGO_HOME_PAGE"
        opencode_home = b"OPENCODE_CONSOLE_PAGE"

        class DjangoHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if self.path.startswith("/_auth/handoff"):
                    body = b"handoff"
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1/ignored")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.startswith("/_internal/ai-console/auth/"):
                    self.send_response(200)
                    self.send_header("X-Upstream-Port", str(self.server.opencode_port))
                    self.send_header("X-Upstream-Auth", "Basic dGVzdA==")
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(django_home)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(django_home)

            def log_message(self, format, *args):
                return

        class OpenCodeHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(opencode_home)))
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                self.wfile.write(opencode_home)

            def log_message(self, format, *args):
                return

        django = ThreadingHTTPServer(("127.0.0.1", 0), DjangoHandler)
        opencode = ThreadingHTTPServer(("127.0.0.1", 0), OpenCodeHandler)
        django.opencode_port = opencode.server_address[1]
        threading.Thread(target=django.serve_forever, daemon=True).start()
        threading.Thread(target=opencode.serve_forever, daemon=True).start()

        proxy_sock = socket.socket()
        proxy_sock.bind(("127.0.0.1", 0))
        proxy_port = proxy_sock.getsockname()[1]
        proxy_sock.close()
        proxy = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "deploy" / "opencode" / "local_console_proxy.py"),
                "--listen-port",
                str(proxy_port),
                "--django-base",
                f"http://127.0.0.1:{django.server_address[1]}",
                "--app-base",
                f"http://127.0.0.1:{django.server_address[1]}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 5
            while time.time() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", proxy_port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            else:
                self.fail("local console proxy did not start")

            sock = socket.create_connection(("127.0.0.1", proxy_port), timeout=3)
            sock.sendall(
                b"GET /_auth/handoff?ticket=test&next=/ HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Connection: keep-alive\r\n"
                b"\r\n"
            )
            first = _read_http_response(sock)
            self.assertIn(b"302", first.split(b"\r\n", 1)[0])
            sock.sendall(
                b"GET / HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Cookie: ai_console_session=test\r\n"
                b"Connection: close\r\n"
                b"\r\n"
            )
            try:
                second = _read_http_response(sock)
            except OSError:
                second = b""
            sock.close()
            if opencode_home not in second:
                # The proxy closes after handoff, so the follow-up GET / must
                # succeed on a new connection and still reach OpenCode.
                sock = socket.create_connection(("127.0.0.1", proxy_port), timeout=3)
                sock.sendall(
                    b"GET / HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n"
                    b"Cookie: ai_console_session=test\r\n"
                    b"Connection: close\r\n"
                    b"\r\n"
                )
                second = _read_http_response(sock)
                sock.close()
            self.assertIn(opencode_home, second)
            self.assertNotIn(django_home, second)
        finally:
            proxy.terminate()
            proxy.wait(timeout=5)
            django.shutdown()
            opencode.shutdown()

    def test_local_openrouter_catalog_uses_dev_relay_and_hides_the_key(self):
        import importlib.util
        import tempfile

        spec = importlib.util.spec_from_file_location(
            "local_openrouter_catalog",
            ROOT / "deploy" / "opencode" / "local_openrouter_catalog.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertEqual(
            module.require_dev_relay("https://llm-relay-dev.imcmontanai.ru/api/v1/"),
            "https://llm-relay-dev.imcmontanai.ru/api/v1",
        )
        with self.assertRaises(ValueError):
            module.require_dev_relay("https://llm-relay.imcmontanai.ru/api/v1")
        with self.assertRaises(ValueError):
            module.require_dev_relay("https://openrouter.ai/api/v1")

        aliases = [
            "openrouter/deepseek/deepseek-chat",
            "openrouter/qwen/qwen3.5-27b",
        ]
        self.assertEqual(module.choose_default(aliases), "openrouter/qwen/qwen3.5-27b")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env.dev").write_text(
                "\n".join(
                    [
                        "OPENROUTER_API_BASE=https://llm-relay-dev.imcmontanai.ru/api/v1",
                        "OPENROUTER_API_KEY=stand-secret-value",
                        "",
                    ]
                ),
                encoding="utf-8",
            )

            def fake_fetch(url, api_key="", timeout=25.0):
                self.assertEqual(url, "https://llm-relay-dev.imcmontanai.ru/api/v1/models")
                self.assertEqual(api_key, "stand-secret-value")
                return {
                    "data": [
                        {"id": "qwen/qwen3.5-27b"},
                        {"id": "deepseek/deepseek-chat"},
                        {"id": "openai/text-embedding-3-small"},
                    ]
                }

            result = module.publish_local_catalog(root, fetch=fake_fetch)
            self.assertTrue(result["ok"])
            self.assertEqual(result["default_alias"], "openrouter/qwen/qwen3.5-27b")
            config = (root / "deploy" / "opencode" / "data" / "litellm-openrouter.yaml").read_text(
                encoding="utf-8"
            )
            inventory = (
                root / "deploy" / "opencode" / "data" / "openrouter-inventory.json"
            ).read_text(encoding="utf-8")
            self.assertIn("openrouter/qwen/qwen3.5-27b", config)
            self.assertIn("os.environ/OPENROUTER_API_KEY", config)
            self.assertIn("os.environ/OPENROUTER_API_BASE", config)
            self.assertNotIn("stand-secret-value", config)
            self.assertNotIn("stand-secret-value", inventory)
            self.assertNotIn("openrouter.ai", config)
            self.assertNotIn("text-embedding-3-small", config)

            (root / ".env.dev").write_text(
                "OPENROUTER_API_BASE=https://llm-relay-dev.imcmontanai.ru/api/v1\n",
                encoding="utf-8",
            )
            missing = module.publish_local_catalog(root, fetch=fake_fetch)
            self.assertEqual(missing["reason"], "key missing")


def _read_http_response(sock: socket.socket) -> bytes:
    sock.settimeout(3)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    length = 0
    for line in head.decode("iso-8859-1", "replace").split("\r\n")[1:]:
        if line.lower().startswith("content-length:"):
            length = int(line.split(":", 1)[1].strip())
    body = rest
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            break
        body += chunk
    return head + b"\r\n\r\n" + body
