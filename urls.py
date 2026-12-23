from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include
from django.views.generic import TemplateView, RedirectView
from django.http import HttpResponse
from django.templatetags.static import static as static_url

from django.contrib.auth.views import LogoutView
from core.views import home_entry, RememberMeLoginView, dsh_open
from core.ai_console.views import (
    ai_console_auth_check,
    ai_console_entry,
    ai_console_handoff,
    ai_console_upload_draft,
    ai_console_wake,
)
from nextcloud_app.mcp_guard_views import (
    evaluate_mcp_write,
    onlyoffice_lock_status,
    record_mcp_audit,
)
from nextcloud_app.sso_views import local_nextcloud_continue, local_nextcloud_open
from core.row_order import row_order_save
from users_app.views import register_view, verify_view, resend_code_view

from openai_app import views as openai_views
from office_addin.views import manifest_xml
from logs_app.views_ingest import api_logs_ingest
from logs_app.views import logs_config

urlpatterns = [
    path("taskpane.html", TemplateView.as_view(template_name="taskpane.html"), name="taskpane"),
    path("", home_entry, name="home"),
    path("dsh/", dsh_open, name="dsh_open"),
    path("cloud/open/", local_nextcloud_open, name="local_nextcloud_open"),
    path("cloud/open/continue/", local_nextcloud_continue, name="local_nextcloud_continue"),
    path("ai-console/", ai_console_entry, name="ai_console_entry"),
    path("ai-console/wake/", ai_console_wake, name="ai_console_wake"),
    path("ai-console/drafts/upload/", ai_console_upload_draft, name="ai_console_upload_draft"),
    path("_internal/ai-console/auth/", ai_console_auth_check, name="ai_console_auth_check"),
    path(
        "_internal/nextcloud-mcp/onlyoffice-lock/",
        onlyoffice_lock_status,
        name="nextcloud_mcp_onlyoffice_lock",
    ),
    path(
        "_internal/nextcloud-mcp/evaluate/",
        evaluate_mcp_write,
        name="nextcloud_mcp_evaluate",
    ),
    path(
        "_internal/nextcloud-mcp/audit/",
        record_mcp_audit,
        name="nextcloud_mcp_audit",
    ),
    path("_auth/handoff", ai_console_handoff, name="ai_console_handoff"),
    path("_auth/handoff/", ai_console_handoff),
    path("core/row-order/<slug:key>/", row_order_save, name="row_order_save"),
#   path("", TemplateView.as_view(template_name="index.html"), name="home"),
    path("policy/",    include("policy_app.urls")),
    path("blocks/",    include(("blocks_app.urls", "blocks_app"),   namespace="blocks_app")),
    path("onedrive/",  include("onedrive_app.urls")),
    path("openai/",    include("openai_app.urls")),
    path("gdrive/",    include("googledrive_app.urls")),
    path("debugger/",  include("debugger_app.urls", namespace="debugger_app")),
    path("checklists/", include(("checklists_app.urls", "checklists_app"), namespace="checklists_app")),
    path("api/addin/", include("office_addin.urls")),
    path("api/addin/push-llm/", openai_views.push_llm_to_addin, name="push_llm_to_addin"),
    path("addin/manifest.xml", manifest_xml, name="addin_manifest"),
    path("api/addin/", include("office_addin.urls")),
    path("", include("docops_queue.urls")),
    path("api/macroops/", include("macroops_app.urls")),
    path("logs/api/logs/ingest/", api_logs_ingest, name="logs_ingest"),
    path("logs/api/config", logs_config, name="logs_config"),
    path("api/logs/ingest/", api_logs_ingest),
    path("logs/",      include(("logs_app.urls", "logs_app"), namespace="logs_app")),
    path("yadisk/", include("yandexdisk_app.urls")),
    path("classifiers/", include("classifiers_app.urls")),
    path("contacts/", include("contacts_app.urls")),
    path("group/", include("group_app.urls")),
    path("experts/", include("experts_app.urls")),
    path("users/", include("users_app.urls")),
    path("", include("notifications_app.urls")),
    path("contracts/", include("contracts_app.urls")),
    path("letters/", include("letters_app.urls")),
    path("worktime/", include("worktime_app.urls")),
    path("learning/", include(("learning_app.urls", "learning_app"), namespace="learning_app")),
    path("", include("proposals_app.urls")),
    path("o/", include(("core.oidc_urls", "oauth2_provider"), namespace="oauth2_provider")),
    path("smtp/", include("smtp_app.urls")),
    path(
        "addin/commands.html",
        TemplateView.as_view(template_name="docops_queue/commands.html"),
        name="addin_commands",
    ),
    path("blockseditor/", include(("blockseditor_app.urls", "blockseditor_app"), namespace="blockseditor_app")),

    # Auth
    path("accounts/login/", RememberMeLoginView.as_view(), name="login"),
    path("accounts/logout/", LogoutView.as_view(next_page="login"), name="logout"),
    path("accounts/register/", register_view, name="register"),
    path("accounts/profile/", include("userprofile_app.urls")),
    path("accounts/verify/<str:token>/", verify_view, name="verify_email"),
    path("accounts/resend-code/<str:token>/", resend_code_view, name="resend_code"),
    path("admin/", admin.site.urls),
    path("health/", lambda r: HttpResponse("OK")),
    path("", include("projects_app.urls")),
    path("", include("requests_app.urls")),
]

urlpatterns += [
    path("favicon.ico", RedirectView.as_view(
        url=static_url("core/icons/favicon.ico"), permanent=False
    )),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
else:
    from django.urls import re_path
    from django.views.static import serve
    urlpatterns += [
        re_path(r"^media/(?P<path>.*)$", serve, {"document_root": settings.MEDIA_ROOT}),
    ]