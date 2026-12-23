from .base import *

DEBUG = True
READ_DOTENV = True  # читаем .env локально

OPENAI_FILTER_MODELS = False
OPENAI_ALLOWED_PREFIXES = ("gpt-4", "gpt-4o", "o4")

AI_CONSOLE_CTL_SUDO = False
AI_CONSOLE_CTL_SCRIPT = str(BASE_DIR / "deploy" / "opencode" / "opencode-ctl-local.sh")
AI_CONSOLE_CTL_TIMEOUT = 180.0
_LOCAL_OPENCODE_ROOT = BASE_DIR / "deploy" / "opencode" / "data"
OFFICE_AI_USERS_ROOT = str(_LOCAL_OPENCODE_ROOT / "users")
CONSOLE_MODELS_CTL_SUDO = False
CONSOLE_MODELS_CTL_SCRIPT = str(BASE_DIR / "deploy" / "litellm" / "console-models-ctl.sh")
CONSOLE_MODELS_INVENTORY = str(BASE_DIR / "deploy" / "litellm" / "model-inventory.json")
AI_CONSOLE_ALLOW_DERIVED_FERNET = True
AI_CONSOLE_COOKIE_SECURE = False
AI_CONSOLE_COOKIE_DOMAIN = ""
AI_CONSOLE_AUTO_PROVISION_STAFF = True
# Local LiteLLM on this machine may run without a virtual-key database.
# Production keeps AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK off.
AI_CONSOLE_ALLOW_MASTER_KEY_FALLBACK = True
if not (AI_CONSOLE_PUBLIC_URL or "").strip() or AI_CONSOLE_PUBLIC_URL in {
    "https://ai.imcmontanai.ru",
    "http://127.0.0.1:8000",
}:
    AI_CONSOLE_PUBLIC_URL = "http://127.0.0.1:8010"
if "host.docker.internal" not in ALLOWED_HOSTS:
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, "host.docker.internal"]
if not (AI_CONSOLE_APP_URL or "").strip() or AI_CONSOLE_APP_URL == "https://imcmontanai.ru":
    AI_CONSOLE_APP_URL = "http://127.0.0.1:8000"

# Local Nextcloud SSO talks to Django on the developer machine. Production
# keeps its own issuer, RSA key, and discovery document.
LOCAL_OIDC_DOCKER_DISCOVERY = True
LOCAL_NEXTCLOUD_SSO_HANDOFF = True
_LOCAL_OIDC_KEY_FILE = BASE_DIR / "deploy" / "nextcloud" / "local-oidc.key"
if not (OIDC_RSA_PRIVATE_KEY or "").strip() and _LOCAL_OIDC_KEY_FILE.is_file():
    OIDC_RSA_PRIVATE_KEY = _LOCAL_OIDC_KEY_FILE.read_text().strip()
_local_oidc_issuer = (OIDC_ISSUER_URL or "").strip()
# The OnlyOffice Project panel loads Django from http://127.0.0.1:8000.
# Keep the local issuer on that host so Cloud SSO and the panel share
# the same session cookie. Production issuer stays in env/prod settings.
if (
    (not _local_oidc_issuer)
    or ("imcmontanai.ru" in _local_oidc_issuer)
    or _local_oidc_issuer.startswith("http://localhost:")
    or _local_oidc_issuer.startswith("http://127.0.0.1:")
):
    OIDC_ISSUER_URL = "http://127.0.0.1:8000/o"
OAUTH2_PROVIDER = {
    **OAUTH2_PROVIDER,
    "OIDC_ENABLED": bool(OIDC_RSA_PRIVATE_KEY),
    "OIDC_RSA_PRIVATE_KEY": OIDC_RSA_PRIVATE_KEY,
    "OIDC_ISS_ENDPOINT": OIDC_ISSUER_URL,
}
for _local_origin in ("http://127.0.0.1:8000", "http://localhost:8000"):
    if _local_origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS = [*CSRF_TRUSTED_ORIGINS, _local_origin]

if not (DSH_BASE_URL or "").strip():
    DSH_BASE_URL = "http://127.0.0.1:3080"
if not (DSH_LAUNCH_URL_FILE or "").strip():
    DSH_LAUNCH_URL_FILE = str(BASE_DIR / "deploy" / "dsh" / "data" / "web-launch.url")
if not (DSH_HOME or "").strip():
    DSH_HOME = str(BASE_DIR / "deploy" / "dsh" / "data" / "home")
_LOCAL_DSH_BIN = BASE_DIR / "deploy" / "dsh" / "data" / "npm" / "node_modules" / ".bin" / "dsh"
if not (DSH_HEADLESS_CMD or "").strip() and _LOCAL_DSH_BIN.exists():
    DSH_HEADLESS_CMD = f"{_LOCAL_DSH_BIN} --profile headless"


def _local_nvm_bin_dir():
    nvm_versions = Path.home() / ".nvm" / "versions" / "node"
    if not nvm_versions.is_dir():
        return None
    preferred = sorted(nvm_versions.glob("v22*"), reverse=True)
    fallback = sorted(nvm_versions.glob("v2[0-9]*"), reverse=True)
    for version_dir in preferred + fallback:
        if (version_dir / "bin" / "node").exists():
            return version_dir / "bin"
    return None


_local_path_dirs = []
_local_nvm = _local_nvm_bin_dir()
if _local_nvm:
    _local_path_dirs.append(str(_local_nvm))
if _LOCAL_DSH_BIN.exists():
    _local_path_dirs.append(str(_LOCAL_DSH_BIN.parent))
if not (DSH_NODE_BIN or "").strip() and _local_path_dirs:
    DSH_NODE_BIN = os.pathsep.join(_local_path_dirs)
if not (DSH_NPM_CACHE or "").strip():
    DSH_NPM_CACHE = str(BASE_DIR / "deploy" / "dsh" / "data" / "cache" / "npm")
if not (DSH_SORT_WORKSPACE or "").strip():
    DSH_SORT_WORKSPACE = str(BASE_DIR / "deploy" / "dsh" / "data" / "sort-runs")
DSH_SORT_ALLOW_LOCAL_INBOX = True
if not DSH_SORT_LOCAL_ROOTS:
    DSH_SORT_LOCAL_ROOTS = (
        str(Path.home() / "Desktop" / "Workspace"),
        str(BASE_DIR / "tmp"),
    )
REPORT_CHECK_ALLOW_LOCAL_FOLDER = True
# Nextcloud embeds OnlyOffice, and the Project panel iframe is inside that
# editor. CSP frame-ancestors must allow both local origins. Production
# keeps the cloud/office hostnames from env.
for _local_plugin_origin in (
    "http://127.0.0.1:8092",
    "http://localhost:8092",
    "http://127.0.0.1:8091",
    "http://localhost:8091",
):
    if _local_plugin_origin not in OFFICE_DSH_PLUGIN_ORIGINS:
        OFFICE_DSH_PLUGIN_ORIGINS = [*OFFICE_DSH_PLUGIN_ORIGINS, _local_plugin_origin]
CONTRACT_PROJECT_ALLOW_LOCAL_FOLDER = True
PROPOSAL_ALLOW_LOCAL_FOLDER = True
# Кнопка «Создать рабочее пространство» в реестре на локальном полигоне
# пишет в Nextcloud на 127.0.0.1. Боевой settings.prod этот флаг не ставит,
# а при удалённом адресе Nextcloud флаг ничего не переключает.
LOCAL_PROJECT_WORKSPACE = True
OFFICE_DSH_MOUNT_SCRIPT = str(BASE_DIR / "deploy" / "dsh" / "mount-project-local.sh")
OFFICE_DSH_MOUNT_SUDO = False
OFFICE_DSH_ENV_FILE = ""
# Под тестами раскладка строк оценивается по метрикам: ONLYOFFICE и LibreOffice не запускаются.
# Медиа тестов пишется во временный каталог, чтобы загрузка образцов не затирала файлы локальной базы.
if "test" in sys.argv or any("pytest" in arg for arg in sys.argv):
    import tempfile
    REPORT_LAYOUT_RENDERER = "estimate"
    MEDIA_ROOT = tempfile.mkdtemp(prefix="ai-app-test-media-")
if not REPORT_CHECK_LOCAL_ROOTS:
    REPORT_CHECK_LOCAL_ROOTS = (
        str(Path.home()),
        str(BASE_DIR),
        "/tmp",
        "/private/tmp",
    )

# WhiteNoise в dev, чтобы статика работала под Daphne
WHITENOISE_AUTOREFRESH = True       # авто-перечитывать файлы без collectstatic
WHITENOISE_USE_FINDERS = True       # искать статику через finders в DEBUG