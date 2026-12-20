import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from core.console_models import import_inventory, key_allow_list, sync_console_key_models
from core.models import ConsoleGatewayModel, PersonalAiConsole

User = get_user_model()
ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy" / "litellm"


def _catalog():
    import sys

    if str(DEPLOY) not in sys.path:
        sys.path.insert(0, str(DEPLOY))
    import console_model_catalog

    return console_model_catalog


class ConsoleModelCatalogHelperTests(SimpleTestCase):
    def test_chat_filter_drops_non_chat_and_wildcards(self):
        catalog = _catalog()
        self.assertTrue(catalog.is_chat_model("Qwen/Qwen3.5-27B"))
        self.assertTrue(catalog.is_chat_model("qwen3.8-omni-flash"))
        self.assertTrue(catalog.is_chat_model("qwen3.8-27b-local"))
        self.assertFalse(catalog.is_chat_model("text-embedding-v4"))
        self.assertFalse(catalog.is_chat_model("qwen-image-plus"))
        self.assertFalse(catalog.is_chat_model("qwen3-tts-flash"))
        self.assertFalse(catalog.is_chat_model("qwen3-asr-flash"))
        self.assertFalse(catalog.is_chat_model("qwen-vl-ocr"))
        self.assertFalse(catalog.is_chat_model("qwen3-omni-flash-realtime"))
        self.assertFalse(catalog.is_chat_model("alibaba/*"))
        self.assertFalse(catalog.is_chat_model("ccai-pro"))

    def test_aliases_keep_current_scheme(self):
        catalog = _catalog()
        self.assertEqual(catalog.console_alias("siliconflow", "Qwen/Qwen3.5-27B"), "Qwen/Qwen3.5-27B")
        self.assertEqual(catalog.console_alias("alibaba", "qwen-plus"), "alibaba/qwen-plus")
        self.assertEqual(catalog.console_alias("deepseek", "deepseek-flash"), "deepseek/deepseek-flash")
        self.assertEqual(catalog.console_alias("sglang", "qwen3.8-27b-local"), "qwen3.8-27b-local")
        self.assertEqual(
            catalog.console_alias("openrouter", "deepseek/deepseek-chat"),
            "openrouter/deepseek/deepseek-chat",
        )

    def test_failed_provider_refresh_keeps_last_models(self):
        catalog = _catalog()
        inventory = catalog.merge_provider_result(
            catalog.empty_inventory(),
            "alibaba",
            ok=True,
            models=[{"upstream_id": "qwen-plus", "alias": "alibaba/qwen-plus"}],
        )
        kept = catalog.merge_provider_result(
            inventory,
            "alibaba",
            ok=False,
            error="HTTP 503",
        )
        self.assertEqual(
            kept["providers"]["alibaba"]["models"],
            [{"upstream_id": "qwen-plus", "alias": "alibaba/qwen-plus"}],
        )
        self.assertFalse(kept["providers"]["alibaba"]["ok"])
        self.assertNotIn("sk-", json.dumps(kept))

    def test_publish_is_live_intersect_enabled_and_keeps_prices(self):
        catalog = _catalog()
        seed = catalog.load_seed(DEPLOY / "console-model-seed.json")
        inventory = {
            "providers": {
                "siliconflow": {
                    "ok": True,
                    "models": [
                        {"upstream_id": "Qwen/Qwen3.5-27B", "alias": "Qwen/Qwen3.5-27B"},
                        {"upstream_id": "Qwen/Qwen3.5-9B", "alias": "Qwen/Qwen3.5-9B"},
                    ],
                },
                "sglang": {
                    "ok": True,
                    "models": [
                        {"upstream_id": "qwen3.8-27b-local", "alias": "qwen3.8-27b-local"}
                    ],
                },
            }
        }
        published = catalog.build_published_catalog(
            inventory,
            ["Qwen/Qwen3.5-27B", "qwen3.8-27b-local", "alibaba/*"],
            seed,
        )
        names = [item["model_name"] for item in published]
        self.assertEqual(names, ["Qwen/Qwen3.5-27B", "qwen3.8-27b-local"])
        qwen = published[0]
        self.assertGreater(qwen["model_info"]["input_cost_per_token"], 0)
        self.assertEqual(published[1]["model_info"]["input_cost_per_token"], 0)
        rendered = catalog.render_litellm_config(published)
        self.assertNotIn("*", rendered)
        self.assertNotRegex(rendered, r"sk-[A-Za-z0-9]{8,}")

    def test_openrouter_route_uses_relay_env_base(self):
        catalog = _catalog()
        entry = catalog.build_model_entry(
            "openrouter",
            "qwen/qwen3.5-27b",
            "openrouter/qwen/qwen3.5-27b",
            {},
        )
        self.assertEqual(entry["litellm_params"]["api_base"], "os.environ/OPENROUTER_API_BASE")
        self.assertEqual(entry["litellm_params"]["api_key"], "os.environ/OPENROUTER_API_KEY")
        self.assertNotIn("openrouter.ai", json.dumps(entry))

    def test_refresh_skips_openrouter_without_key_and_filters_chat(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "refresh_model_inventory",
            DEPLOY / "refresh-model-inventory.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        def fake_fetch(url, api_key="", timeout=25.0):
            if "siliconflow" in url:
                return {
                    "data": [
                        {"id": "Qwen/Qwen3.5-27B"},
                        {"id": "text-embedding-v3"},
                    ]
                }
            if "llm-relay" in url:
                raise AssertionError(url)
            if "maas.aliyuncs.com" in url or "dashscope" in url or url.endswith("/models"):
                if "deepseek.com" in url:
                    return {"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]}
                if "30000" in url:
                    return {"data": [{"id": "qwen3.8-27b-local"}]}
                return {
                    "data": [
                        {"id": "qwen-plus"},
                        {"id": "qwen-image-plus"},
                    ]
                }
            raise AssertionError(url)

        env = {
            "SILICONFLOW_API_KEY": "present",
            "SILICONFLOW_API_BASE": "https://api.siliconflow.com/v1",
            "DASHSCOPE_WS_API_KEY": "present",
            "DASHSCOPE_API_BASE": "https://ws.example.test/compatible-mode/v1",
            "DEEPSEEK_API_KEY": "present",
            "SGLANG_API_KEY": "none",
            "OPENROUTER_API_KEY": "",
        }
        inventory = module.refresh_inventory(env, {"providers": {}}, fetch=fake_fetch)
        aliases = [row["alias"] for row in _catalog().inventory_models(inventory)]
        self.assertIn("Qwen/Qwen3.5-27B", aliases)
        self.assertIn("alibaba/qwen-plus", aliases)
        self.assertIn("deepseek/deepseek-flash", aliases)
        self.assertIn("qwen3.8-27b-local", aliases)
        self.assertNotIn("text-embedding-v3", aliases)
        self.assertNotIn("alibaba/qwen-image-plus", aliases)
        self.assertNotIn("openrouter", inventory["providers"])
        dumped = json.dumps(inventory)
        self.assertNotIn("present", dumped)
        self.assertNotIn("sk-", dumped)

    def test_refresh_reads_openrouter_through_relay_base(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "refresh_model_inventory",
            DEPLOY / "refresh-model-inventory.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        seen = []

        def fake_fetch(url, api_key="", timeout=25.0):
            seen.append(url)
            if "siliconflow" in url:
                return {"data": [{"id": "Qwen/Qwen3.5-27B"}]}
            if "deepseek.com" in url:
                return {"data": [{"id": "deepseek-flash"}]}
            if "30000" in url:
                return {"data": [{"id": "qwen3.8-27b-local"}]}
            if "llm-relay.imcmontanai.ru/api/v1/models" in url:
                return {"data": [{"id": "qwen/qwen3.5-27b"}]}
            if "maas.aliyuncs.com" in url or "dashscope" in url or "example.test" in url:
                return {"data": [{"id": "qwen-plus"}]}
            raise AssertionError(url)

        env = {
            "SILICONFLOW_API_KEY": "present",
            "SILICONFLOW_API_BASE": "https://api.siliconflow.com/v1",
            "DASHSCOPE_WS_API_KEY": "present",
            "DASHSCOPE_API_BASE": "https://ws.example.test/compatible-mode/v1",
            "DEEPSEEK_API_KEY": "present",
            "SGLANG_API_KEY": "none",
            "OPENROUTER_API_KEY": "present",
            "OPENROUTER_API_BASE": "https://llm-relay.imcmontanai.ru/api/v1",
        }
        inventory = module.refresh_inventory(env, {"providers": {}}, fetch=fake_fetch)
        aliases = [row["alias"] for row in _catalog().inventory_models(inventory)]
        self.assertIn("openrouter/qwen/qwen3.5-27b", aliases)
        self.assertTrue(any("llm-relay.imcmontanai.ru/api/v1/models" in url for url in seen))
        self.assertFalse(any("openrouter.ai" in url for url in seen))

    def test_bootstrap_catalog_has_working_seed_and_no_stale_alibaba(self):
        catalog = _catalog()
        seed = catalog.load_seed(DEPLOY / "console-model-seed.json")
        config = (DEPLOY / "litellm-config.yaml").read_text(encoding="utf-8")
        self.assertIn("Qwen/Qwen3.5-27B", seed["enabled_aliases"])
        self.assertIn("qwen3.8-27b-local", seed["enabled_aliases"])
        self.assertNotIn("alibaba/deepseek-v4-flash", seed["enabled_aliases"])
        self.assertNotIn("alibaba/qwen-turbo", config)
        self.assertNotIn("openrouter/", config)
        self.assertNotIn("*", config)
        self.assertGreaterEqual(len(seed["enabled_aliases"]), 70)


class ConsoleGatewayModelAdminTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            username="model-admin@example.com",
            email="model-admin@example.com",
            password="Secret123!",
        )
        self.staff = User.objects.create_user(
            username="model-staff@example.com",
            email="model-staff@example.com",
            password="Secret123!",
            is_staff=True,
        )
        self.client = Client()

    def _inventory(self, aliases):
        providers = {}
        catalog = _catalog()
        for alias in aliases:
            if alias.startswith("alibaba/"):
                provider, upstream = "alibaba", alias.split("/", 1)[1]
            elif alias.startswith("deepseek/"):
                provider, upstream = "deepseek", alias.split("/", 1)[1]
            elif alias == "qwen3.8-27b-local":
                provider, upstream = "sglang", alias
            else:
                provider, upstream = "siliconflow", alias
            block = providers.setdefault(provider, {"ok": True, "models": []})
            block["models"].append({"upstream_id": upstream, "alias": alias})
        return {"updated_at": "2026-12-20T00:00:00+00:00", "providers": providers}

    def test_staff_cannot_open_model_admin(self):
        self.client.force_login(self.staff)
        response = self.client.get("/admin/core/consolegatewaymodel/")
        self.assertIn(response.status_code, {302, 403})

    def test_superuser_sees_model_admin(self):
        ConsoleGatewayModel.objects.create(
            alias="Qwen/Qwen3.5-27B",
            provider="siliconflow",
            upstream_id="Qwen/Qwen3.5-27B",
            enabled=True,
            present=True,
            input_cost_per_token=0.00000026,
            output_cost_per_token=0.00000208,
        )
        self.client.force_login(self.superuser)
        response = self.client.get("/admin/core/consolegatewaymodel/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Модели консоли ИИ")
        self.assertContains(response, "Qwen/Qwen3.5-27B")
        self.assertContains(response, "Включена для консолей")

    def test_first_import_seeds_working_models_and_disables_new_ids(self):
        inventory = self._inventory(
            [
                "Qwen/Qwen3.5-27B",
                "Qwen/Qwen3.5-9B",
                "brand-new/chat-model",
                "qwen3.8-27b-local",
            ]
        )
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "inventory.json"
            path.write_text(json.dumps(inventory), encoding="utf-8")
            result = import_inventory(path=path)
        self.assertGreaterEqual(result["enabled"], 2)
        default = ConsoleGatewayModel.objects.get(alias="Qwen/Qwen3.5-27B")
        self.assertTrue(default.enabled)
        self.assertTrue(default.present)
        fresh = ConsoleGatewayModel.objects.get(alias="brand-new/chat-model")
        self.assertFalse(fresh.enabled)
        self.assertTrue(fresh.present)

    def test_missing_ids_are_forced_off_and_cannot_be_reenabled(self):
        first = self._inventory(["Qwen/Qwen3.5-27B", "alibaba/qwen-plus", "qwen3.8-27b-local"])
        second = self._inventory(["Qwen/Qwen3.5-27B", "qwen3.8-27b-local"])
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "inventory.json"
            path.write_text(json.dumps(first), encoding="utf-8")
            import_inventory(path=path)
            path.write_text(json.dumps(second), encoding="utf-8")
            import_inventory(path=path)
        stale = ConsoleGatewayModel.objects.get(alias="alibaba/qwen-plus")
        self.assertFalse(stale.present)
        self.assertFalse(stale.enabled)
        stale.enabled = True
        stale.save(update_fields=["enabled"])
        self.client.force_login(self.superuser)
        with patch("core.admin.publish_console_catalog", return_value="") as publish:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(
                    f"/admin/core/consolegatewaymodel/{stale.pk}/change/",
                    {"enabled": "on", "_save": "Save"},
                )
        self.assertEqual(response.status_code, 302)
        stale.refresh_from_db()
        self.assertFalse(stale.enabled)
        publish.assert_called()

    def test_admin_publish_waits_until_the_transaction_commits(self):
        row = ConsoleGatewayModel.objects.create(
            alias="Qwen/Qwen3.5-9B",
            provider="siliconflow",
            upstream_id="Qwen/Qwen3.5-9B",
            enabled=False,
            present=True,
            input_cost_per_token=0.0000001,
            output_cost_per_token=0.0000002,
        )
        self.client.force_login(self.superuser)
        with patch("core.admin.publish_console_catalog", return_value="") as publish:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                response = self.client.post(
                    f"/admin/core/consolegatewaymodel/{row.pk}/change/",
                    {"enabled": "on", "_save": "Save"},
                )
            self.assertEqual(response.status_code, 302)
            publish.assert_not_called()
            self.assertTrue(callbacks)
            for callback in callbacks:
                callback()
            publish.assert_called()
        row.refresh_from_db()
        self.assertTrue(row.enabled)

    def test_key_allow_list_uses_enabled_present_models(self):
        ConsoleGatewayModel.objects.create(
            alias="Qwen/Qwen3.5-27B",
            provider="siliconflow",
            upstream_id="Qwen/Qwen3.5-27B",
            enabled=True,
            present=True,
        )
        ConsoleGatewayModel.objects.create(
            alias="alibaba/qwen-plus",
            provider="alibaba",
            upstream_id="qwen-plus",
            enabled=False,
            present=True,
        )
        self.assertEqual(key_allow_list(), ["Qwen/Qwen3.5-27B"])

        class FakeClient:
            def __init__(self):
                self.updated = []

            def is_configured(self):
                return True

            def update_key(self, key, **kwargs):
                self.updated.append((key, kwargs.get("models")))
                return {"ok": True}

        user = User.objects.create_user(
            username="console-user@example.com",
            email="console-user@example.com",
            password="Secret123!",
            is_staff=True,
        )
        from cryptography.fernet import Fernet
        from core.ai_console.crypto import encrypt_secret

        fernet = Fernet.generate_key().decode("ascii")
        with override_settings(AI_CONSOLE_FERNET_KEY=fernet, AI_CONSOLE_ALLOW_DERIVED_FERNET=False):
            PersonalAiConsole.objects.create(
                user=user,
                slot=0,
                enabled=True,
                litellm_virtual_key_encrypted=encrypt_secret("sk-virtual-user"),
            )
            fake = FakeClient()
            updated = sync_console_key_models(client=fake)
        self.assertEqual(updated, 1)
        self.assertEqual(fake.updated, [("sk-virtual-user", ["Qwen/Qwen3.5-27B"])])
