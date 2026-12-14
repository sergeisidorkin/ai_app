from __future__ import annotations

import logging
import time

from django.db import transaction

from checklists_app.models import ProjectWorkspace
from core.cloud_paths import (
    PROJECTS_SECTION_FOLDER,
    PROPOSALS_SECTION_FOLDER,
    cloud_year_folder,
    normalize_cloud_path,
)
from core.cloud_storage import (
    get_nextcloud_root_path,
    get_primary_cloud_storage_label,
    is_nextcloud_primary,
    local_project_workspace_enabled,
    registration_workspace_storage_label,
)
from policy_app.models import DEPARTMENT_HEAD_GROUP
from users_app.models import Employee
from yandexdisk_app.workspace import (
    DEFAULT_SOURCE_DATA_FOLDER,
    REGISTRATION_STANDARD_FOLDERS,
    WorkspaceResult,
    _build_item_folder_name,
    _build_numbered_section_folder_name,
    _build_folder_tree,
    _build_project_folder_name,
    _build_project_workspace_path,
    _sanitize,
    _sanitize_relative_path,
)

from .api import NextcloudApiClient, NextcloudApiError, NextcloudShare
from .models import NextcloudUserLink
from .provisioning import _should_manage_in_nextcloud, ensure_nextcloud_account

logger = logging.getLogger(__name__)

_FOLDER_MAX_RETRIES = 5
_FOLDER_RETRY_WAIT_BASE = 3.0
_FOLDER_RETRY_WAIT_MAX = 10.0

_LINK_MAX_RETRIES = 30
_LINK_RETRY_WAIT_BASE = 30.0
_LINK_RETRY_WAIT_MAX = 35.0

_HEARTBEAT_INTERVAL = 2.0

def _heartbeat_sleep(seconds, progress, total):
    """Sleep in small chunks, yielding heartbeat progress events to keep
    the streaming HTTP connection alive."""
    waited = 0.0
    while waited < seconds:
        chunk = min(_HEARTBEAT_INTERVAL, seconds - waited)
        time.sleep(chunk)
        waited += chunk
        yield {"current": progress, "total": total}


def _ensure_folder_with_heartbeat(client, owner_user_id, path, progress, total):
    """Create a folder with generator-level retries and heartbeat events.

    Uses short backoff (3-10s) because folder creation is not subject to
    Nextcloud's share rate-limit — transient errors resolve quickly.
    """
    for attempt in range(_FOLDER_MAX_RETRIES):
        try:
            return client.ensure_folder(owner_user_id, path)
        except NextcloudApiError as exc:
            if attempt == _FOLDER_MAX_RETRIES - 1:
                raise
            wait = min(_FOLDER_RETRY_WAIT_BASE + attempt * 2.0, _FOLDER_RETRY_WAIT_MAX)
            logger.warning(
                "Folder creation failed for %s (attempt %d/%d), "
                "retrying in %.0fs: %s",
                path, attempt + 1, _FOLDER_MAX_RETRIES, wait, exc,
            )
            yield from _heartbeat_sleep(wait, progress, total)
    raise NextcloudApiError(f"Failed to create folder after {_FOLDER_MAX_RETRIES} attempts: {path}")


def _ensure_link_with_heartbeat(client, owner_user_id, path, progress, total):
    """Create a public link share with generator-level retries and heartbeat events.

    Uses ``_quick=True`` so that the internal HTTP layer fails fast on 429;
    the longer wait (with heartbeats) happens here in the generator, keeping
    the streaming connection alive.

    Long backoff (30-35s) accounts for Nextcloud's share rate-limit window.
    """
    for attempt in range(_LINK_MAX_RETRIES):
        try:
            return client.ensure_public_link_share(owner_user_id, path, _quick=True)
        except NextcloudApiError as exc:
            if attempt == _LINK_MAX_RETRIES - 1:
                raise
            wait = min(_LINK_RETRY_WAIT_BASE + attempt * 2.0, _LINK_RETRY_WAIT_MAX)
            logger.warning(
                "Public link creation failed for %s (attempt %d/%d), "
                "retrying in %.0fs: %s",
                path, attempt + 1, _LINK_MAX_RETRIES, wait, exc,
            )
            yield from _heartbeat_sleep(wait, progress, total)
    raise NextcloudApiError(f"Failed to create public link after {_LINK_MAX_RETRIES} attempts: {path}")


def create_proposal_workspace(
    user,
    proposal,
    *,
    client: NextcloudApiClient | None = None,
    return_share_target: bool = False,
) -> str | tuple[str, str]:
    client = client or NextcloudApiClient()
    if not client.is_configured:
        raise NextcloudApiError("Nextcloud не настроен для создания рабочей папки ТКП.")

    base_root = get_nextcloud_root_path()
    if not base_root:
        raise NextcloudApiError("Не задан корневой каталог Nextcloud в разделе «Подключения».")
    if not proposal.year:
        raise NextcloudApiError("Невозможно создать рабочую папку ТКП в Nextcloud: не заполнено поле «Год».")

    owner_user_id = client.username

    proposal_path = build_proposal_workspace_path(proposal, base_root=base_root)
    base = "/" if base_root == "/" else base_root.rstrip("/")
    tkp_root_path = client.ensure_folder(owner_user_id, _join_path(base, _sanitize(PROPOSALS_SECTION_FOLDER)))
    year_path = client.ensure_folder(owner_user_id, _join_path(tkp_root_path, _sanitize(str(proposal.year))))
    proposal_path = client.ensure_folder(owner_user_id, proposal_path)

    user_link = ensure_nextcloud_account(user, client=client)
    if not user_link or not user_link.nextcloud_user_id:
        raise NextcloudApiError("Не удалось определить Nextcloud-пользователя автора записи ТКП.")

    share = client.ensure_user_share(
        owner_user_id,
        proposal_path,
        user_link.nextcloud_user_id,
        permissions=NextcloudApiClient.EDITOR_PERMISSIONS,
    )
    share_target_path = str(getattr(share, "target_path", "") or "").strip()
    if return_share_target:
        return proposal_path, share_target_path
    return proposal_path


def create_basic_project_workspace_stream(
    user,
    project,
    *,
    client: NextcloudApiClient | None = None,
):
    from projects_app.models import RegistrationWorkspaceFolder

    client = client or NextcloudApiClient()
    if not client.is_configured:
        yield WorkspaceResult(False, "Nextcloud не настроен для создания рабочих пространств.")
        return

    base_root = get_nextcloud_root_path()
    if not base_root and local_project_workspace_enabled():
        base_root = "/"
    if not base_root:
        yield WorkspaceResult(False, "Не задан корневой каталог Nextcloud в разделе «Подключения».")
        return
    base = "/" if base_root == "/" else base_root.rstrip("/")

    user_rows = list(
        RegistrationWorkspaceFolder.objects
        .filter(user=user)
        .order_by("position")
        .values_list("level", "name")
    )
    if not user_rows:
        user_rows = list(
            RegistrationWorkspaceFolder.objects
            .filter(user__isnull=True)
            .order_by("position")
            .values_list("level", "name")
        )
    folder_paths = (
        _build_folder_tree(user_rows, project=project)
        if user_rows
        else [_sanitize(name) for name in REGISTRATION_STANDARD_FOLDERS]
    )

    confirmed_performer_users = _confirmed_project_performer_users(project)
    manager_employee = _resolve_project_manager_employee(project)
    editor_employees = _project_permission_editor_employees(project, manager_employee)
    total = 3 + len(folder_paths) + len(editor_employees) + len(confirmed_performer_users)
    current = 0
    owner_user_id = client.username

    try:
        manager_link = None
        if manager_employee is not None:
            manager_link = _ensure_nextcloud_link_for_user(
                manager_employee.user,
                client=client,
                display_name=_employee_full_name(manager_employee),
            )
        if manager_link is None:
            yield WorkspaceResult(False, "Не удалось определить Nextcloud-пользователя руководителя проекта.")
            return
        editor_links = []
        for employee in editor_employees:
            if employee.pk == manager_employee.pk:
                editor_links.append(manager_link)
                continue
            link = _ensure_nextcloud_link_for_user(
                employee.user,
                client=client,
                display_name=_employee_full_name(employee),
            )
            if not link or not link.nextcloud_user_id:
                raise NextcloudApiError("Не удалось определить Nextcloud-пользователя участника проекта.")
            editor_links.append(link)
        projects_root_path = yield from _ensure_folder_with_heartbeat(
            client, owner_user_id, _join_path(base, _sanitize(PROJECTS_SECTION_FOLDER)), current, total,
        )
        current += 1
        yield {"current": current, "total": total}

        year_str = cloud_year_folder(project.year)
        year_path = yield from _ensure_folder_with_heartbeat(
            client, owner_user_id, _join_path(projects_root_path, _sanitize(year_str)), current, total,
        )
        current += 1
        yield {"current": current, "total": total}

        project_folder = _build_project_folder_name(project)
        project_path = yield from _ensure_folder_with_heartbeat(
            client, owner_user_id, _join_path(year_path, project_folder), current, total,
        )
        current += 1
        yield {"current": current, "total": total}

        for rel_path in folder_paths:
            yield from _ensure_folder_with_heartbeat(
                client, owner_user_id, _join_path(project_path, rel_path), current, total,
            )
            current += 1
            yield {"current": current, "total": total}

        for editor_link in editor_links:
            client.ensure_user_share(
                owner_user_id,
                project_path,
                editor_link.nextcloud_user_id,
                permissions=NextcloudApiClient.EDITOR_PERMISSIONS,
            )
            current += 1
            yield {"current": current, "total": total}

        for performer_user in confirmed_performer_users:
            performer_link = _ensure_nextcloud_link_for_user(performer_user, client=client)
            if not performer_link or not performer_link.nextcloud_user_id:
                raise NextcloudApiError("Не удалось определить Nextcloud-пользователя исполнителя проекта.")
            client.ensure_user_share(
                owner_user_id,
                project_path,
                performer_link.nextcloud_user_id,
                permissions=NextcloudApiClient.EDITOR_PERMISSIONS,
            )
            current += 1
            yield {"current": current, "total": total}
    except NextcloudApiError as exc:
        yield WorkspaceResult(False, str(exc))
        return

    from projects_app.office_dsh_mount import attach_project_workspace_to_dsh

    workspace, _created = ProjectWorkspace.objects.update_or_create(
        project=project,
        defaults={
            "disk_path": project_path,
            "public_url": client.build_files_url(project_path),
            "created_by": user,
        },
    )
    mount = attach_project_workspace_to_dsh(workspace)
    storage_label = registration_workspace_storage_label()
    if not mount.ok:
        yield WorkspaceResult(
            False,
            "Папка в облаке создана, но корень DSH не смонтирован: " + mount.message,
        )
        return
    yield WorkspaceResult(
        True,
        f"Рабочее пространство в облачном хранилище «{storage_label}» создано, корень DSH готов.",
    )


def create_source_data_workspace_stream(
    user,
    project,
    *,
    client: NextcloudApiClient | None = None,
):
    from collections import OrderedDict

    from checklists_app.models import (
        ChecklistItem,
        SourceDataItemFolder,
        SourceDataSectionFolder,
        SourceDataWorkspace,
    )
    from policy_app.models import TypicalSection
    from projects_app.models import Performer

    client = client or NextcloudApiClient()
    if not client.is_configured:
        yield WorkspaceResult(False, "Nextcloud не настроен для создания пространства исходных данных.")
        return

    base_path, err = _resolve_nextcloud_source_data_base(user, project)
    if err:
        yield err
        return

    approved_qs = (
        Performer.objects
        .filter(
            registration=project,
            info_approval_status=Performer.InfoApprovalStatus.APPROVED,
            typical_section__isnull=False,
        )
        .exclude(typical_section__is_system=True)
        .exclude(typical_section__code__iexact="DSC")
        .values_list("asset_name", "typical_section_id")
        .distinct()
    )
    approved_pairs = set(approved_qs)
    if not approved_pairs:
        yield WorkspaceResult(False, "Нет согласованных строк — папки не созданы.")
        return

    approved_section_ids = {sid for _, sid in approved_pairs}
    unique_assets = sorted({asset for asset, _ in approved_pairs})
    multi_asset = len(unique_assets) > 1

    product_rank_map = getattr(project, "product_rank_map", {})
    product_ids = list(product_rank_map.keys())
    if not product_ids and getattr(project, "type_id", None):
        product_ids = [project.type_id]
        product_rank_map = {project.type_id: 1}
    all_sections = list(
        TypicalSection.objects
        .filter(product_id__in=product_ids)
        .exclude(is_system=True)
        .exclude(code__iexact="DSC")
        .order_by("position", "id")
    ) if product_ids else []
    all_sections.sort(
        key=lambda section: (
            product_rank_map.get(section.product_id, 999999),
            section.position,
            section.id,
        )
    )
    section_nn = {sec.id: idx for idx, sec in enumerate(all_sections, start=1)}

    items_by_section = OrderedDict()
    items_qs = (
        ChecklistItem.objects
        .filter(project=project, section_id__in=approved_section_ids)
        .select_related("section")
        .order_by("section__position", "section__id", "position", "id")
    )
    for item in items_qs:
        items_by_section.setdefault(item.section_id, []).append(item)

    single_asset_name = unique_assets[0] if not multi_asset else ""
    total = 0
    if multi_asset:
        total += len(unique_assets)
    for asset in (unique_assets if multi_asset else [single_asset_name]):
        for sec in all_sections:
            if sec.id not in approved_section_ids:
                continue
            if multi_asset and (asset, sec.id) not in approved_pairs:
                continue
            total += 1
            total += len(items_by_section.get(sec.id, []))
    current = 0
    owner_user_id = client.username

    section_upserts = []
    item_upserts = []
    existing_section_urls = {
        (row.section_id, row.asset_name): row.public_url
        for row in SourceDataSectionFolder.objects.filter(project=project)
    }
    existing_item_urls = {
        (row.checklist_item_id, row.asset_name): row.public_url
        for row in SourceDataItemFolder.objects.filter(project=project)
    }

    try:
        for asset in (unique_assets if multi_asset else [single_asset_name]):
            if multi_asset:
                asset_path = yield from _ensure_folder_with_heartbeat(
                    client, owner_user_id, _join_path(base_path, _sanitize(asset)), current, total,
                )
                current += 1
                yield {"current": current, "total": total}
            else:
                asset_path = base_path

            for section in all_sections:
                if section.id not in approved_section_ids:
                    continue
                if multi_asset and (asset, section.id) not in approved_pairs:
                    continue

                nn = section_nn[section.id]
                section_folder = _build_numbered_section_folder_name(nn, section)
                section_disk_path = yield from _ensure_folder_with_heartbeat(
                    client, owner_user_id, _join_path(asset_path, section_folder), current, total,
                )
                section_public_url = existing_section_urls.get((section.id, asset), "")
                section_upserts.append(
                    (
                        {"project": project, "section": section, "asset_name": asset},
                        {"disk_path": section_disk_path, "public_url": section_public_url},
                    )
                )
                current += 1
                yield {"current": current, "total": total}

                for item in items_by_section.get(section.id, []):
                    item_folder = _build_item_folder_name(item)
                    item_disk_path = yield from _ensure_folder_with_heartbeat(
                        client, owner_user_id, _join_path(section_disk_path, item_folder), current, total,
                    )
                    item_public_url = existing_item_urls.get((item.id, asset), "")
                    if not item_public_url:
                        item_public_url = yield from _ensure_link_with_heartbeat(
                            client, owner_user_id, item_disk_path, current, total,
                        )
                    item_upserts.append(
                        (
                            {"project": project, "checklist_item": item, "asset_name": asset},
                            {"disk_path": item_disk_path, "public_url": item_public_url},
                        )
                    )
                    current += 1
                    yield {"current": current, "total": total}
    except NextcloudApiError as exc:
        yield WorkspaceResult(False, str(exc))
        return

    with transaction.atomic():
        for lookup, defaults in section_upserts:
            SourceDataSectionFolder.objects.update_or_create(**lookup, defaults=defaults)
        for lookup, defaults in item_upserts:
            SourceDataItemFolder.objects.update_or_create(**lookup, defaults=defaults)
        SourceDataWorkspace.objects.update_or_create(
            project=project,
            defaults={"disk_path": base_path, "created_by": user},
        )

    storage_label = get_primary_cloud_storage_label()
    yield WorkspaceResult(True, f"Пространство исходных данных в облачном хранилище «{storage_label}» успешно создано.")


def _resolve_project_manager_employee(project) -> Employee | None:
    manager_prs_id = _normalize_person_lookup(getattr(project, "project_manager_prs_id", "") or "")
    manager_name = _normalize_person_lookup(getattr(project, "project_manager", "") or "")
    if not manager_prs_id and not manager_name:
        return None

    from projects_app.project_roles import SLOT_MANAGER, slot_employees_queryset

    match = None
    employees = slot_employees_queryset(SLOT_MANAGER).filter(user__is_active=True, user__is_staff=True)
    if manager_prs_id:
        for employee in employees:
            if manager_prs_id == _normalize_person_lookup(_employee_prs_id(employee)):
                match = employee
                break

    if match is None and manager_name:
        for employee in employees:
            if manager_name in _employee_lookup_values(employee):
                match = employee
                break
    return match


def _project_permission_editor_employees(project, manager_employee=None) -> list:
    """Держатели позиций проекта с правом «Редактор рабочей папки проекта в Nextcloud».

    Руководитель проекта, найденный по сокращённому ФИО, тоже считается держателем своей позиции.
    """
    from experts_app.project_permissions import PERM_NEXTCLOUD_EDITOR
    from projects_app.project_roles import SLOT_MANAGER, employee_slot_permissions, registration_permission_holders

    holders = [
        employee
        for employee in registration_permission_holders(project, PERM_NEXTCLOUD_EDITOR)
        if employee.user.is_active and employee.user.is_staff
    ]
    if (
        manager_employee is not None
        and all(employee.pk != manager_employee.pk for employee in holders)
        and PERM_NEXTCLOUD_EDITOR in employee_slot_permissions(manager_employee).get(SLOT_MANAGER, ())
    ):
        holders.insert(0, manager_employee)
    return holders


def grant_existing_project_workspace_editor_access(project_id, *, client: NextcloudApiClient | None = None) -> int:
    """Выдаёт редакторам рабочей папки доступ к уже созданному пространству проекта.

    Состав такой же, как при создании пространства: назначенные на проект держатели
    права «Редактор рабочей папки проекта в Nextcloud». Руководитель и координатор
    попадают сюда, если это право есть у их специальности.
    """
    from projects_app.models import ProjectRegistration

    if not project_id or not is_nextcloud_primary():
        return 0

    project = ProjectRegistration.objects.filter(pk=project_id).first()
    if project is None:
        return 0
    workspace = ProjectWorkspace.objects.filter(project_id=project.pk).first()
    disk_path = (getattr(workspace, "disk_path", "") or "").strip()
    if not disk_path:
        return 0

    client = client or NextcloudApiClient()
    if not client.is_configured:
        return 0

    manager_employee = _resolve_project_manager_employee(project)
    employees = _project_permission_editor_employees(project, manager_employee)
    granted = 0
    for employee in employees:
        user = getattr(employee, "user", None)
        if user is None or not _should_manage_in_nextcloud(user):
            continue
        try:
            link = _ensure_nextcloud_link_for_user(
                user,
                client=client,
                display_name=_employee_full_name(employee),
            )
            if not link or not link.nextcloud_user_id:
                logger.warning(
                    "Skip Nextcloud workspace share for project %s: employee %s has no Nextcloud user.",
                    project.pk,
                    employee.pk,
                )
                continue
            client.ensure_user_share(
                client.username,
                disk_path,
                link.nextcloud_user_id,
                permissions=NextcloudApiClient.EDITOR_PERMISSIONS,
            )
            granted += 1
        except NextcloudApiError:
            logger.exception(
                "Failed to share Nextcloud workspace %s with employee %s",
                disk_path,
                employee.pk,
            )
    return granted


def grant_project_workspace_editor_access_for_performers(
    performer_ids,
    *,
    client: NextcloudApiClient | None = None,
) -> int:
    from projects_app.models import Performer

    normalized_ids = sorted({int(value) for value in performer_ids or [] if str(value).strip()})
    if not normalized_ids:
        return 0

    client = client or NextcloudApiClient()
    if not client.is_configured:
        raise NextcloudApiError("Nextcloud не настроен для предоставления доступа к рабочему пространству проекта.")

    performers = list(
        Performer.objects
        .select_related("employee", "employee__user", "registration")
        .filter(
            pk__in=normalized_ids,
            participation_response=Performer.ParticipationResponse.CONFIRMED,
            employee__user__isnull=False,
            employee__user__is_active=True,
            employee__user__is_staff=True,
        )
        .exclude(employee__user__email="")
        .order_by("registration_id", "employee__user_id", "id")
    )
    direction_head_by_performer_id = _direction_head_by_performer(performers)
    workspace_by_project_id = {
        workspace.project_id: workspace
        for workspace in ProjectWorkspace.objects.filter(
            project_id__in={performer.registration_id for performer in performers}
        )
    }

    granted = 0
    seen = set()
    for performer in performers:
        workspace = workspace_by_project_id.get(performer.registration_id)
        if not workspace or not workspace.disk_path:
            continue
        access_users = [performer.employee.user]
        direction_head = direction_head_by_performer_id.get(performer.pk)
        if direction_head and direction_head.user_id:
            access_users.append(direction_head.user)

        for user in access_users:
            share_key = (workspace.project_id, user.pk)
            if share_key in seen:
                continue
            seen.add(share_key)
            if not _should_manage_in_nextcloud(user):
                continue
            link = _ensure_nextcloud_link_for_user(user, client=client)
            if not link or not link.nextcloud_user_id:
                raise NextcloudApiError("Не удалось определить Nextcloud-пользователя участника проекта.")
            client.ensure_user_share(
                client.username,
                workspace.disk_path,
                link.nextcloud_user_id,
                permissions=NextcloudApiClient.EDITOR_PERMISSIONS,
            )
            granted += 1
    return granted


def revoke_contract_folder_access_for_user(
    user_id: int | None,
    folder_path: str,
    *,
    client: NextcloudApiClient | None = None,
) -> bool:
    from django.contrib.auth import get_user_model
    from projects_app.models import Performer

    if not user_id or not folder_path or not is_nextcloud_primary():
        return False

    normalized_folder = normalize_cloud_path(folder_path)
    if normalized_folder == "/":
        return False

    still_assigned = Performer.objects.filter(
        contract_project_disk_folder=normalized_folder,
        employee__user_id=user_id,
    ).exists()
    if still_assigned:
        return False

    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None or not _should_manage_in_nextcloud(user):
        return False

    link = NextcloudUserLink.objects.filter(user=user).first()
    if not link or not link.nextcloud_user_id:
        return False

    client = client or NextcloudApiClient()
    if not client.is_configured:
        return False

    try:
        return client.revoke_user_share(client.username, normalized_folder, link.nextcloud_user_id)
    except NextcloudApiError:
        logger.exception(
            "Failed to revoke Nextcloud contract folder share for user %s at %s",
            user_id,
            normalized_folder,
        )
        return False


def _confirmed_project_performer_users(project):
    from projects_app.models import Performer

    users = []
    seen_user_ids = set()
    performers = (
        Performer.objects
        .select_related("employee", "employee__user")
        .filter(
            registration=project,
            participation_response=Performer.ParticipationResponse.CONFIRMED,
            employee__user__isnull=False,
            employee__user__is_active=True,
            employee__user__is_staff=True,
        )
        .exclude(employee__user__email="")
        .order_by("employee__user_id", "id")
    )
    direction_head_by_performer_id = _direction_head_by_performer(performers)
    for performer in performers:
        access_users = [performer.employee.user]
        direction_head = direction_head_by_performer_id.get(performer.pk)
        if direction_head and direction_head.user_id:
            access_users.append(direction_head.user)
        for user in access_users:
            if not _should_manage_in_nextcloud(user):
                continue
            if user.pk in seen_user_ids:
                continue
            seen_user_ids.add(user.pk)
            users.append(user)
    return users


def _direction_head_by_performer(performers):
    from group_app.expertise_management import ExpertiseAssignmentIndex

    performer_list = list(performers)
    if not performer_list:
        return {}
    loaded = {
        item.pk: item
        for item in performer_list[0].__class__.objects.select_related(
            "typical_section",
            "registration__group_member",
            "employee__user",
        ).filter(pk__in=[item.pk for item in performer_list if item.pk])
    }
    direction_ids = [
        item.typical_section.expertise_dir_id
        for item in loaded.values()
        if item.typical_section_id and item.typical_section.expertise_dir_id
    ]
    index = ExpertiseAssignmentIndex(direction_ids)
    result = {}
    for performer in performer_list:
        source = loaded.get(performer.pk, performer)
        section = getattr(source, "typical_section", None)
        direction_id = getattr(section, "expertise_dir_id", None)
        if not direction_id:
            continue
        group_member = getattr(getattr(source, "registration", None), "group_member", None)
        head = index.operation_head(direction_id, group_member)
        user = getattr(head, "user", None)
        if user is None or not user.is_active or not user.is_staff or not (user.email or "").strip():
            continue
        result[performer.pk] = head
    return result


def _ensure_nextcloud_link_for_user(user, *, client: NextcloudApiClient, display_name: str | None = None):
    existing_link = NextcloudUserLink.objects.filter(user=user).first()
    if existing_link and existing_link.nextcloud_user_id:
        client.enable_user(existing_link.nextcloud_user_id)
        client.set_user_email(existing_link.nextcloud_user_id, (user.email or "").strip())
        client.set_user_display_name(existing_link.nextcloud_user_id, display_name or _user_display_name(user))
        return existing_link

    link = ensure_nextcloud_account(user, client=client)
    if link and link.nextcloud_user_id:
        return link
    return None


def _user_display_name(user) -> str:
    return " ".join(part for part in [user.first_name, user.last_name] if part).strip() or user.get_username()


def _employee_full_name(employee: Employee) -> str:
    parts = [
        (employee.user.last_name or "").strip(),
        (employee.user.first_name or "").strip(),
        (employee.patronymic or "").strip(),
    ]
    return " ".join(part for part in parts if part).strip()


def _employee_short_name(employee: Employee, *, dots: bool = True) -> str:
    last_name = (employee.user.last_name or "").strip()
    initials = []
    for value in ((employee.user.first_name or "").strip(), (employee.patronymic or "").strip()):
        if value:
            initials.append(f"{value[0]}." if dots else value[0])
    return " ".join(part for part in (last_name, "".join(initials)) if part).strip()


def _employee_prs_id(employee: Employee) -> str:
    return (getattr(employee, "formatted_prs_id", "") or "").strip()


def _employee_lookup_values(employee: Employee) -> set[str]:
    values = {
        _employee_prs_id(employee),
        _employee_full_name(employee),
        _employee_short_name(employee),
        _employee_short_name(employee, dots=False),
        (employee.user.email or "").strip(),
        (employee.user.username or "").strip(),
    }
    return {_normalize_person_lookup(value) for value in values if value}


def _normalize_person_lookup(value: str) -> str:
    return " ".join(str(value or "").replace("\xa0", " ").split()).casefold()


def build_viewer_files_url_for_user(
    user,
    owner_path: str,
    *,
    project_share_path: str = "",
    client: NextcloudApiClient | None = None,
) -> str:
    """Return a Files URL for ``owner_path`` as it appears on the current user's disk.

    Project folders are already shared with participants as editors. This only
    looks up that existing share and does not grant extra permissions.
    """
    from nextcloud_app.provisioning import _build_nextcloud_user_id

    normalized_owner = normalize_cloud_path(owner_path)
    if not normalized_owner or normalized_owner == "/":
        return ""

    client = client or NextcloudApiClient()
    if not client.base_url:
        return ""
    if not client.is_configured:
        return client.build_files_url(normalized_owner)

    if user is None or not getattr(user, "is_authenticated", False):
        return ""

    link = NextcloudUserLink.objects.filter(user=user).first()
    viewer_id = (getattr(link, "nextcloud_user_id", "") or "").strip() or _build_nextcloud_user_id(user)
    if viewer_id == client.username:
        return client.build_files_url(normalized_owner)

    share_map: dict[str, NextcloudShare] = {}
    try:
        share_map = client.list_user_shares(client.username, viewer_id)
    except NextcloudApiError as exc:
        logger.warning(
            "Could not load Nextcloud shares for user %s (%s): %s",
            getattr(user, "pk", None),
            viewer_id,
            exc,
        )

    viewer_path = _resolve_viewer_path_from_shares(normalized_owner, share_map)
    if viewer_path:
        return client.build_files_url(viewer_path)

    lookup_paths: list[str] = []
    for candidate in (normalize_cloud_path(project_share_path), normalized_owner):
        if candidate and candidate != "/" and candidate not in lookup_paths:
            lookup_paths.append(candidate)
    current = normalized_owner
    while current and current != "/":
        if current not in lookup_paths:
            lookup_paths.append(current)
        current = current.rsplit("/", 1)[0] or "/"

    for share_path in lookup_paths:
        try:
            share = client.get_user_share(client.username, share_path, viewer_id)
        except NextcloudApiError as exc:
            logger.warning(
                "Could not look up Nextcloud share for user %s at %s: %s",
                viewer_id,
                share_path,
                exc,
            )
            continue
        if share is None:
            continue
        viewer_path = _viewer_path_for_shared_folder(
            normalized_owner,
            share_path,
            getattr(share, "target_path", "") or "",
        )
        if viewer_path:
            return client.build_files_url(viewer_path)
    return ""


def _resolve_viewer_path_from_shares(owner_path: str, share_map: dict) -> str:
    best_path = ""
    best_shared_len = -1
    for shared_path, share in (share_map or {}).items():
        viewer_path = _viewer_path_for_shared_folder(
            owner_path,
            shared_path,
            getattr(share, "target_path", "") or "",
        )
        if not viewer_path:
            continue
        shared_len = len(normalize_cloud_path(shared_path))
        if shared_len > best_shared_len:
            best_path = viewer_path
            best_shared_len = shared_len
    return best_path


def _viewer_path_for_shared_folder(owner_path: str, shared_path: str, share_target_path: str) -> str:
    owner = normalize_cloud_path(owner_path)
    shared = normalize_cloud_path(shared_path)
    target = _normalize_share_target_path(share_target_path)
    if not owner or not shared or not target:
        return ""
    if owner == shared:
        return target
    prefix = f"{shared.rstrip('/')}/"
    if owner.startswith(prefix):
        return _join_path(target, owner[len(prefix):])
    return ""


def _normalize_share_target_path(path: str) -> str:
    target = normalize_cloud_path(path)
    if not target:
        return ""
    root_path = normalize_cloud_path(get_nextcloud_root_path())
    if root_path and root_path != "/" and target.startswith(f"{root_path.rstrip('/')}/"):
        stripped = normalize_cloud_path(target[len(root_path):])
        if stripped:
            return stripped
    return target


def _resolve_nextcloud_source_data_base(user, project):
    from projects_app.models import SourceDataTargetFolder

    base_root = get_nextcloud_root_path()
    if not base_root:
        return None, WorkspaceResult(False, "Не задан корневой каталог Nextcloud в разделе «Подключения».")

    base = "/" if base_root == "/" else base_root.rstrip("/")
    project_path = _build_project_workspace_path(base, project)

    target_obj = SourceDataTargetFolder.objects.filter(user=user).first()
    target_folder = _sanitize_relative_path(
        target_obj.folder_name if target_obj else DEFAULT_SOURCE_DATA_FOLDER
    )
    return _join_path(project_path, target_folder), None


def _join_path(base: str, child: str) -> str:
    clean_base = "/" if base == "/" else str(base or "").rstrip("/")
    clean_child = str(child or "").lstrip("/")
    if not clean_child:
        return clean_base or "/"
    if clean_base in {"", "/"}:
        return "/" + clean_child
    return f"{clean_base}/{clean_child}"


def _build_proposal_workspace_folder_name(proposal) -> str:
    type_name = ""
    if getattr(proposal, "type", None):
        type_name = getattr(proposal.type, "short_name", "") or str(proposal.type)
    return _sanitize(" ".join(part for part in (proposal.short_uid, type_name, proposal.name) if str(part or "").strip()))


def build_proposal_workspace_path(proposal, *, base_root: str | None = None) -> str:
    if not getattr(proposal, "year", None):
        return ""

    root_path = str(base_root or get_nextcloud_root_path() or "").strip()
    if not root_path:
        return ""

    base = "/" if root_path == "/" else root_path.rstrip("/")
    tkp_root_path = _join_path(base, _sanitize(PROPOSALS_SECTION_FOLDER))
    year_path = _join_path(tkp_root_path, _sanitize(str(proposal.year)))
    return _join_path(year_path, _build_proposal_workspace_folder_name(proposal))
