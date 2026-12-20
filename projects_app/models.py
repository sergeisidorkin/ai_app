import calendar
import uuid

from django.conf import settings
from django.db import models, transaction
from django.core.validators import MinValueValidator, MaxValueValidator
from policy_app.models import Product, SYSTEM_DSC_SECTION_CODE, ServiceBlockClassifier, TypicalSection
from policy_app.spec_product import document_spec_section_codes, spec_blocks_by_code
from classifiers_app.models import OKSMCountry, OKVCurrency
from group_app.models import GroupMember
from datetime import date as dt_date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Max
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

DATE_INPUT_ATTRS = {"class": "form-control js-date", "autocomplete": "off"}  # ← хук для JS-пикера
DATE_INPUT_FORMATS = ["%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y"]  # принимаем ISO и ДД.ММ.ГГ
MAX_PROJECT_STAGES = 9


class ProjectRegistrationQuerySet(models.QuerySet):
    def project_records(self):
        return self.filter(stage_project__isnull=True)

    def stage_rows(self):
        return self.filter(stage_project__isnull=False)

    def registry_rows(self):
        parent_ids = self.stage_rows().values("stage_project_id")
        return self.exclude(pk__in=parent_ids)


class ProjectRegistration(models.Model):
    class AgreementType(models.TextChoices):
        MAIN = "MAIN", "Основной договор"
        ADDENDUM = "ADDENDUM", "Допсоглашение"

    position = models.PositiveIntegerField(default=0, db_index=True, verbose_name="Позиция")
    stage_project = models.ForeignKey(
        "self",
        verbose_name="Проект этапа",
        on_delete=models.CASCADE,
        related_name="stages",
        null=True,
        blank=True,
    )
    summary_deferred = models.BooleanField("Отложен", default=False)
    number = models.PositiveIntegerField(
        verbose_name="Номер",
        validators=[MinValueValidator(0), MaxValueValidator(9999)],
    )
    sub_number = models.PositiveSmallIntegerField(
        "№",
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(9)],
    )
    proposal_registration = models.ForeignKey(
        "proposals_app.ProposalRegistration",
        verbose_name="ТКП ID",
        on_delete=models.SET_NULL,
        related_name="linked_project_registrations",
        null=True,
        blank=True,
    )
    contract_project_registration = models.ForeignKey(
        "contracts_app.ContractProjectRegistration",
        verbose_name="Договор ID",
        on_delete=models.SET_NULL,
        related_name="linked_project_registrations",
        null=True,
        blank=True,
    )
    group = models.CharField("Группа", max_length=2, default="RU", db_index=True)
    group_member = models.ForeignKey(
        GroupMember,
        verbose_name="Группа",
        on_delete=models.PROTECT,
        related_name="project_registrations",
        null=True,
        blank=True,
    )
    agreement_sequence = models.PositiveIntegerField(
        "№ этапа-продукта",
        default=0,
        editable=False,
        db_index=True,
    )
    agreement_type = models.CharField(
        "Вид соглашения",
        max_length=20,
        choices=AgreementType.choices,
        default=AgreementType.MAIN,
        db_index=True,
    )
    agreement_number = models.CharField("№ соглашения", max_length=100, blank=True)
    type = models.ForeignKey(
        Product, on_delete=models.PROTECT, null=True, blank=True,
        related_name="project_registrations", verbose_name="Тип"
    )
    products = models.ManyToManyField(
        Product,
        through="ProjectRegistrationProduct",
        related_name="ranked_project_registrations",
        verbose_name="Тип",
        blank=True,
    )
    name = models.CharField("Название", max_length=255)

    short_uid = models.CharField(
        "Проект ID",
        max_length=32,
        unique=True,
        db_index=True,
        blank=True,
        editable=False,
    )

    STATUS_CHOICES = [
        ("Не начат", "Не начат"),
        ("В работе", "В работе"),
        ("На проверке", "На проверке"),
        ("Завершён", "Завершён"),
        ("Отложен", "Отложен"),
    ]
    status = models.CharField("Статус", max_length=20, choices=STATUS_CHOICES, default="Не начат")
    status_date = models.DateField(
        "Дата статуса",
        null=True,
        blank=True,
        help_text="Заполняется автоматически при смене статуса. В админке можно изменить вручную.",
    )
    summary_status_date = models.DateField(
        "Дата статуса сводной строки",
        null=True,
        blank=True,
        help_text="Заполняется автоматически, когда меняется статус сводной строки реестра.",
    )
    launched_at = models.DateField("Дата запуска", null=True, blank=True)
    gantt_data = models.JSONField("Диаграмма Ганта", default=dict, blank=True)

    contract_start = models.DateField("Начало контракта", null=True, blank=True)
    contract_end = models.DateField("Окончание договора", null=True, blank=True)
    contract_end_enabled = models.BooleanField("Окончание договора включено", default=True)
    completion_calc = models.DateField("Окончание, расчет", null=True, blank=True)

    input_data = models.PositiveIntegerField("Исх. данные, дней", null=True, blank=True, default=0)

    stage1_weeks = models.DecimalField(
        "Срок подготовки Предварительного отчёта, мес.",
        max_digits=4,
        decimal_places=1,
        default=0,
        validators=[MinValueValidator(0)],
    )
    stage1_end = models.DateField("Этап 1, дата окончания", null=True, blank=True)
    stage2_weeks = models.DecimalField(
        "Этап 2, недель",
        max_digits=4,
        decimal_places=1,
        default=0,
        validators=[MinValueValidator(0)],
    )
    stage2_end = models.DateField("Этап 2, дата окончания", null=True, blank=True)
    stage3_weeks = models.DecimalField (max_digits=4, decimal_places=1, default=0, validators=[MinValueValidator(0)],)
    term_weeks = models.DecimalField(
        "Срок, недель",
        max_digits=5,
        decimal_places=1,
        default=0,
        validators=[MinValueValidator(0)],
        editable=False,
    )

    deadline = models.DateField("Дедлайн", null=True, blank=True)
    year = models.PositiveIntegerField("Год", null=True, blank=True)
    evaluation_date = models.DateField("Дата оценки", null=True, blank=True)
    project_start_date = models.DateField("Дата начала проекта", null=True, blank=True)
    stage_terms_json = models.JSONField("Сроки этапов", default=list, blank=True)
    terms_columns_json = models.JSONField("Столбцы сроков", default=dict, blank=True)

    country = models.ForeignKey(
        OKSMCountry,
        verbose_name="Страна",
        on_delete=models.SET_NULL,
        related_name="project_registrations",
        null=True,
        blank=True,
    )
    customer = models.CharField("Заказчик", max_length=255, blank=True)
    identifier = models.CharField("Идентификатор", max_length=64, blank=True, default="")
    registration_number = models.CharField("Регистрационный номер", max_length=100, blank=True)
    registration_region = models.CharField("Регион", max_length=255, blank=True, default="")
    registration_date = models.DateField("Дата регистрации", null=True, blank=True)
    customer_identifier_record = models.ForeignKey(
        "classifiers_app.BusinessEntityIdentifierRecord",
        verbose_name="Идентификатор заказчика",
        on_delete=models.SET_NULL,
        related_name="project_customer_registrations",
        null=True,
        blank=True,
    )
    asset_owner = models.CharField("Владелец активов", max_length=255, blank=True, default="")
    asset_owner_matches_customer = models.BooleanField("Совпадает с Заказчиком", default=True)
    asset_owner_country = models.ForeignKey(
        OKSMCountry,
        verbose_name="Страна владельца активов",
        on_delete=models.SET_NULL,
        related_name="project_asset_owner_registrations",
        null=True,
        blank=True,
    )
    asset_owner_identifier = models.CharField("Идентификатор владельца активов", max_length=64, blank=True, default="")
    asset_owner_registration_number = models.CharField(
        "Регистрационный номер владельца активов",
        max_length=100,
        blank=True,
        default="",
    )
    asset_owner_region = models.CharField("Регион владельца активов", max_length=255, blank=True, default="")
    asset_owner_registration_date = models.DateField("Дата регистрации владельца активов", null=True, blank=True)
    asset_owner_identifier_record = models.ForeignKey(
        "classifiers_app.BusinessEntityIdentifierRecord",
        verbose_name="Идентификатор владельца активов",
        on_delete=models.SET_NULL,
        related_name="project_asset_owner_registrations",
        null=True,
        blank=True,
    )
    project_manager = models.CharField("Руководитель проекта", max_length=255, blank=True)
    project_manager_prs_id = models.CharField("ID-PRS руководителя проекта", max_length=32, blank=True, default="")
    project_coordinator = models.CharField("Координатор проекта", max_length=255, blank=True, default="")
    project_coordinator_prs_id = models.CharField(
        "ID-PRS координатора проекта",
        max_length=32,
        blank=True,
        default="",
    )
    contract_subject = models.TextField("Предмет договора", blank=True)

    objects = ProjectRegistrationQuerySet.as_manager()

    class Meta:
        ordering = ["position", "id"]
        verbose_name = "Регистрация проекта"
        verbose_name_plural = "Регистрация проекта"

    def __str__(self):
        base = f"{self.formatted_number}{self.group_alpha2}"
        agreement = self.get_agreement_type_display()
        suffix = f" №{self.agreement_number}" if self.agreement_number else ""
        return f"{base} — {agreement}{suffix} — {self.name}"

    @property
    def display_identifier(self):
        parts = [f"{self.formatted_number} {self.group_display} · {self.get_agreement_type_display()}"]
        if self.agreement_number:
            parts.append(f"№ {self.agreement_number}")
        return " ".join(parts)

    @property
    def formatted_number(self):
        return f"{int(self.number or 0):04d}"

    @property
    def group_alpha2(self):
        member = self._resolved_group_member()
        if member:
            return (member.country_alpha2 or "").strip().upper()
        return (self.group or "").strip().upper()

    @property
    def group_order_number(self):
        member = self._resolved_group_member()
        if member:
            return int(member.country_order_number or 0)
        return 0

    @property
    def group_display(self):
        member = self._resolved_group_member()
        if member:
            return member.group_code_label
        return self.group_alpha2

    def _resolved_group_member(self):
        if not self.group_member_id:
            return None
        cached = getattr(self, "_group_member_cache", None)
        if cached and cached.pk == self.group_member_id:
            return cached
        member = GroupMember.objects.filter(pk=self.group_member_id).first()
        self._group_member_cache = member
        return member

    @classmethod
    def refresh_short_uids_for_group_members(cls, group_member_ids):
        registrations = list(
            cls.objects
            .select_related("group_member", "contract_project_registration")
            .filter(group_member_id__in=group_member_ids)
        )
        if not registrations:
            return
        cls._bulk_refresh_short_uids(registrations)

    @classmethod
    def stage_code(cls, project_uid, digit):
        uid = str(project_uid or "")
        if len(uid) < 8:
            return uid
        return f"{uid[:7]}{digit}{uid[7:]}"

    @classmethod
    def _bulk_refresh_short_uids(cls, registrations):
        projects = [item for item in registrations if not item.stage_project_id]
        to_refresh = []
        for registration in projects:
            new_uid = registration._build_short_uid()
            if registration.short_uid == new_uid:
                continue
            registration.short_uid = f"tmp{registration.pk}{uuid.uuid4().hex[:8]}"
            to_refresh.append((registration, new_uid))

        if to_refresh:
            with transaction.atomic():
                cls.objects.bulk_update([item[0] for item in to_refresh], ["short_uid"])
                for registration, new_uid in to_refresh:
                    registration.short_uid = new_uid
                cls.objects.bulk_update([item[0] for item in to_refresh], ["short_uid"])
        parent_ids = [item.pk for item in projects]
        parent_ids.extend(item.stage_project_id for item in registrations if item.stage_project_id)
        cls._refresh_stage_codes(parent_ids)

    @classmethod
    def _refresh_stage_codes(cls, project_ids):
        ids = []
        for project_id in project_ids:
            if project_id and project_id not in ids:
                ids.append(project_id)
        if not ids:
            return
        parents = {
            row.pk: row.short_uid
            for row in cls.objects.filter(pk__in=ids, stage_project__isnull=True).only("id", "short_uid")
        }
        if not parents:
            return
        stages = list(
            cls.objects.filter(stage_project_id__in=parents.keys())
            .order_by("stage_project_id", "position", "id")
            .only("id", "short_uid", "stage_project_id")
        )
        grouped = {}
        for stage in stages:
            grouped.setdefault(stage.stage_project_id, []).append(stage)
        pending = []
        for project_id, rows in grouped.items():
            uid = parents.get(project_id) or ""
            if len(uid) < 10:
                continue
            single = len(rows) == 1
            for index, stage in enumerate(rows, start=1):
                if not single and index > MAX_PROJECT_STAGES:
                    continue
                digit = "0" if single else str(index)
                new_uid = cls.stage_code(uid, digit)
                if stage.short_uid == new_uid:
                    continue
                stage.short_uid = f"tmp{stage.pk}{uuid.uuid4().hex[:8]}"
                pending.append((stage, new_uid))
        if not pending:
            return
        with transaction.atomic():
            cls.objects.bulk_update([item[0] for item in pending], ["short_uid"])
            for stage, new_uid in pending:
                stage.short_uid = new_uid
            cls.objects.bulk_update([item[0] for item in pending], ["short_uid"])

    @classmethod
    def refresh_number_sequences(cls, numbers):
        normalized_numbers = []
        for number in numbers:
            if number is None:
                continue
            try:
                normalized_numbers.append(int(number))
            except (TypeError, ValueError):
                continue
        if not normalized_numbers:
            return

        registrations = list(
            cls.objects
            .select_related("group_member", "contract_project_registration")
            .filter(number__in=set(normalized_numbers), stage_project__isnull=True)
            .order_by("number", "position", "id")
        )
        if not registrations:
            return

        by_number = {}
        for registration in registrations:
            by_number.setdefault(registration.number, []).append(registration)

        to_refresh = []
        for group in by_number.values():
            total_for_number = len(group)
            by_contract = {}
            for registration in group:
                by_contract.setdefault(registration.contract_project_registration_id, []).append(registration)
            for contract_group in by_contract.values():
                for index, registration in enumerate(contract_group, start=1):
                    sequence = 0 if total_for_number == 1 else index
                    current_sequence = int(registration.agreement_sequence or 0)
                    registration.agreement_sequence = sequence
                    new_uid = registration._build_short_uid()
                    if current_sequence == sequence and registration.short_uid == new_uid:
                        continue
                    registration.short_uid = f"tmp{registration.pk}{uuid.uuid4().hex[:8]}"
                    to_refresh.append((registration, sequence, new_uid))

        if to_refresh:
            with transaction.atomic():
                cls.objects.bulk_update([item[0] for item in to_refresh], ["short_uid"])
                for registration, sequence, new_uid in to_refresh:
                    registration.agreement_sequence = sequence
                    registration.short_uid = new_uid
                cls.objects.bulk_update(
                    [item[0] for item in to_refresh],
                    ["agreement_sequence", "short_uid"],
                )
        cls._refresh_stage_codes([item.pk for item in registrations])

    def save(self, *args, **kwargs):
        old_number = None
        old_position = None
        old_contract_project_registration_id = None
        old_status = None
        old_status_date = None
        old_summary_deferred = None
        old_summary_status_date = None
        if self.pk:
            original = (
                ProjectRegistration.objects
                .filter(pk=self.pk)
                .values(
                    "number",
                    "position",
                    "contract_project_registration_id",
                    "status",
                    "status_date",
                    "summary_deferred",
                    "summary_status_date",
                )
                .first()
            )
            if original:
                old_number = original["number"]
                old_position = original["position"]
                old_contract_project_registration_id = original["contract_project_registration_id"]
                old_status = original["status"]
                old_status_date = original["status_date"]
                old_summary_deferred = original["summary_deferred"]
                old_summary_status_date = original["summary_status_date"]
        member = self._resolved_group_member()
        if member:
            self.group = member.country_alpha2 or self.group
        if self.stage_project_id:
            if not self.short_uid:
                self.short_uid = f"tmp{uuid.uuid4().hex[:16]}"
                update_fields = kwargs.get("update_fields")
                if update_fields is not None and "short_uid" not in update_fields:
                    kwargs["update_fields"] = set(update_fields) | {"short_uid"}
        else:
            sequence_needs_refresh = self.agreement_sequence is None or not self.pk
            if not sequence_needs_refresh:
                sequence_needs_refresh = self._needs_agreement_sequence_refresh()
            if sequence_needs_refresh:
                new_sequence = self._build_agreement_sequence()
                if self.agreement_sequence != new_sequence:
                    self.agreement_sequence = new_sequence
                    update_fields = kwargs.get("update_fields")
                    if update_fields is not None and "agreement_sequence" not in update_fields:
                        kwargs["update_fields"] = set(update_fields) | {"agreement_sequence"}
        if (
            not self.agreement_number
            and self.group_alpha2 == "RU"
            and self.agreement_type == self.AgreementType.MAIN
        ):
            self.agreement_number = f"IMCM/{self.number}"
        if self.stage_terms_json:
            self.term_weeks = self._calculate_term_weeks()
            self.completion_calc = self.stage2_end
        else:
            self.stage1_end = self._calculate_stage1_end()
            self.stage2_end = self._calculate_stage2_end()
            self.term_weeks = self._calculate_term_weeks()
            self.completion_calc = self._calculate_completion_calc()
        if not self.stage_project_id and (not self.short_uid or self._needs_uid_refresh()):
            self.short_uid = self._build_short_uid()
            update_fields = kwargs.get("update_fields")
            if update_fields is not None and "short_uid" not in update_fields:
                kwargs["update_fields"] = set(update_fields) | {"short_uid"}
        update_fields = kwargs.get("update_fields")
        persisted_fields = None if update_fields is None else set(update_fields)
        status_persisted = persisted_fields is None or "status" in persisted_fields
        should_sync_summary = (
            old_status is not None and old_status != self.status and status_persisted
        )
        if should_sync_summary:
            explicit_status_date = persisted_fields is not None and "status_date" in persisted_fields
            if persisted_fields is None and self.status_date != old_status_date:
                explicit_status_date = True
            if not explicit_status_date:
                self.status_date = None if self.status == "Не начат" else timezone.localdate()
                if update_fields is not None:
                    update_fields = set(update_fields) | {"status_date"}
                    kwargs["update_fields"] = update_fields
        deferred_persisted = persisted_fields is None or "summary_deferred" in persisted_fields
        if (
            "summary_deferred" in self.__dict__
            and old_summary_deferred is not None
            and old_summary_deferred != self.summary_deferred
            and deferred_persisted
        ):
            explicit_summary_date = (
                persisted_fields is not None and "summary_status_date" in persisted_fields
            )
            if (
                persisted_fields is None
                and "summary_status_date" in self.__dict__
                and self.summary_status_date != old_summary_status_date
            ):
                explicit_summary_date = True
            if not explicit_summary_date:
                self.summary_status_date = timezone.localdate()
                if update_fields is not None:
                    kwargs["update_fields"] = set(update_fields) | {"summary_status_date"}
        super().save(*args, **kwargs)
        if should_sync_summary:
            from .registration_summary import sync_summary_status_date_for_status_change

            sync_summary_status_date_for_status_change(self, old_status)
        update_fields = kwargs.get("update_fields")
        should_refresh_sequences = update_fields is None or bool(
            {
                "number",
                "position",
                "group",
                "group_member",
                "contract_project_registration",
                "agreement_sequence",
                "short_uid",
            }
            & set(update_fields)
        )
        if should_refresh_sequences and (
            old_number != self.number
            or old_position != self.position
            or old_contract_project_registration_id != self.contract_project_registration_id
            or old_number is None
        ):
            self.refresh_number_sequences([old_number, self.number])

    def _calculate_stage1_end(self):
        if not self.contract_start:
            return None
        return self._add_contract_months(self.contract_start, self.stage1_weeks)

    def _calculate_stage2_end(self):
        if not self.stage1_end:
            return None
        weeks = Decimal(self.stage2_weeks or 0) * Decimal("7")
        total = weeks
        if total < 0:
            total = Decimal("0")
        rounded_days = int(total.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        return self.stage1_end + timedelta(days=rounded_days)

    def _calculate_term_weeks(self):
        stage1 = (Decimal(self.stage1_weeks or 0) * Decimal("30")) / Decimal("7")
        stage2 = Decimal(self.stage2_weeks or 0)
        total = stage1 + stage2
        if total < 0:
            total = Decimal("0")
        return total.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)

    def _calculate_completion_calc(self):
        return self.stage2_end

    @staticmethod
    def _contract_month_end_day(year, month):
        return calendar.monthrange(year, month)[1]

    @classmethod
    def _add_contract_months(cls, value, months):
        if not value:
            return value
        safe_months = max(Decimal(months or 0), Decimal("0"))
        whole_months = int(safe_months)
        fractional_days = int(((safe_months - whole_months) * Decimal("30")) + Decimal("0.5"))
        month_index = (value.month - 1) + whole_months
        year = value.year + month_index // 12
        month = month_index % 12 + 1
        day = min(value.day, cls._contract_month_end_day(year, month))
        return dt_date(year, month, day) + timedelta(days=fractional_days)

    def _needs_uid_refresh(self):
        if not self.pk:
            return True
        orig = (
            ProjectRegistration.objects
            .filter(pk=self.pk)
            .values(
                "number",
                "position",
                "group",
                "group_member_id",
                "agreement_sequence",
                "contract_project_registration_id",
            )
            .first()
        )
        return (
            not orig
            or orig["number"] != self.number
            or orig["position"] != self.position
            or orig["group"] != self.group
            or orig["group_member_id"] != self.group_member_id
            or orig["agreement_sequence"] != self.agreement_sequence
            or orig["contract_project_registration_id"] != self.contract_project_registration_id
        )

    def _needs_agreement_sequence_refresh(self):
        if not self.pk:
            return True
        orig = (
            ProjectRegistration.objects
            .filter(pk=self.pk)
            .values("number", "position", "contract_project_registration_id")
            .first()
        )
        return (
            not orig
            or orig["number"] != self.number
            or orig["position"] != self.position
            or orig["contract_project_registration_id"] != self.contract_project_registration_id
        )

    def _build_agreement_sequence(self):
        siblings = list(
            ProjectRegistration.objects
            .filter(number=self.number, stage_project__isnull=True)
            .exclude(pk=self.pk)
            .order_by("position", "id")
            .values_list("position", "id", "contract_project_registration_id")
        )
        if not siblings:
            return 0
        same_contract_siblings = [
            (position, pk)
            for position, pk, contract_id in siblings
            if contract_id == self.contract_project_registration_id
        ]
        if not self.pk:
            return len(same_contract_siblings) + 1
        current_key = (self.position or 0, self.pk)
        earlier = sum(
            1
            for position, pk in same_contract_siblings
            if (position or 0, pk) < current_key
        )
        return earlier + 1

    def _build_short_uid(self):
        return (
            f"{self.formatted_number}"
            f"{self.contract_project_sequence}"
            f"{self.agreement_sequence}"
            f"{self.group_order_number}"
            f"{self.group_alpha2}"
        )

    @property
    def owning_project_id(self):
        return self.stage_project_id or self.pk

    @property
    def filter_type_label(self):
        own = self.type_short_display
        if own or self.stage_project_id:
            return own
        labels = []
        prefetched = getattr(self, "_prefetched_objects_cache", {})
        if "stages" in prefetched:
            stages = list(prefetched["stages"])
        elif self.pk:
            stages = list(
                self.stages.select_related("type").prefetch_related("product_links__product").order_by("position", "id")
            )
        else:
            stages = []
        for stage in stages:
            label = stage.type_short_display
            if label and label not in labels:
                labels.append(label)
        return "-".join(labels)

    @property
    def gantt_registration_id(self):
        if self.stage_project_id:
            return self.pk
        prefetched = getattr(self, "_prefetched_objects_cache", {})
        if "stages" in prefetched:
            stages = list(prefetched["stages"])
        elif self.pk:
            stages = list(self.stages.order_by("position", "id")[:2])
        else:
            stages = []
        if len(stages) == 1:
            return stages[0].pk
        return self.pk

    @classmethod
    def get_for_code(cls, short_uid):
        code = str(short_uid or "").strip()
        if not code:
            return None
        row = (
            cls.objects.select_related("type", "stage_project", "group_member")
            .filter(short_uid=code)
            .first()
        )
        if row is None or row.stage_project_id is not None:
            return row
        stages = list(
            row.stages.select_related("type", "group_member").order_by("position", "id")[:2]
        )
        if len(stages) == 1:
            return stages[0]
        return row

    @property
    def contract_project_sequence(self):
        if not self.contract_project_registration_id:
            return "00"
        contract = getattr(self, "contract_project_registration", None)
        short_uid = (getattr(contract, "short_uid", "") or "").strip().upper()
        if not short_uid:
            from contracts_app.models import ContractProjectRegistration

            short_uid = (
                ContractProjectRegistration.objects
                .filter(pk=self.contract_project_registration_id)
                .values_list("short_uid", flat=True)
                .first()
                or ""
            ).strip().upper()
        digits = "".join(ch for ch in short_uid if ch.isdigit())
        if len(digits) >= 6:
            return digits[4:6]
        return "00"

    def _ordered_product_links(self):
        prefetched = getattr(self, "_prefetched_objects_cache", {})
        if "product_links" in prefetched:
            return list(prefetched["product_links"])
        if not self.pk:
            return []
        return list(
            self.product_links.select_related("product").order_by("rank", "id")
        )

    def ordered_products(self):
        links = self._ordered_product_links()
        if links:
            return [link.product for link in links if getattr(link, "product_id", None)]
        return [self.type] if self.type else []

    @property
    def ordered_product_ids(self):
        return [product.pk for product in self.ordered_products() if getattr(product, "pk", None)]

    @property
    def product_rank_map(self):
        return {product_id: index for index, product_id in enumerate(self.ordered_product_ids, start=1)}

    @property
    def has_products(self):
        return bool(self.ordered_products())

    def has_product(self, product_or_id):
        if not product_or_id:
            return False
        product_id = getattr(product_or_id, "pk", product_or_id)
        return any(getattr(product, "pk", None) == product_id for product in self.ordered_products())

    @property
    def type_short_names(self):
        labels = []
        seen = set()
        for product in self.ordered_products():
            label = (
                getattr(product, "short_name", "")
                or str(product or "")
            ).strip()
            if label and label not in seen:
                seen.add(label)
                labels.append(label)
        return labels

    @property
    def type_short_display(self):
        return "-".join(self.type_short_names)

    @property
    def type_display(self):
        labels = []
        seen = set()
        for product in self.ordered_products():
            label = (
                getattr(product, "display_name", "")
                or getattr(product, "name_ru", "")
                or getattr(product, "name_en", "")
                or getattr(product, "short_name", "")
                or str(product or "")
            ).strip()
            if label and label not in seen:
                seen.add(label)
                labels.append(label)
        return "-".join(labels)

    @property
    def primary_product(self):
        products = self.ordered_products()
        return products[0] if products else None


class RegistrationGroupSummaryState(models.Model):
    number = models.PositiveIntegerField(
        "Номер",
        validators=[MinValueValidator(0), MaxValueValidator(9999)],
    )
    group_label = models.CharField("Группа", max_length=64, blank=True, default="")
    deferred = models.BooleanField("Отложен", default=False)
    status_date = models.DateField("Дата статуса", null=True, blank=True)

    class Meta:
        verbose_name = "Статус сводной строки реестра"
        verbose_name_plural = "Статусы сводных строк реестра"
        constraints = [
            models.UniqueConstraint(
                fields=["number", "group_label"],
                name="uniq_registration_group_summary_state",
            )
        ]

    def __str__(self):
        label = self.group_label or "—"
        state = "Отложен" if self.deferred else "по этапам"
        return f"{int(self.number or 0):04d}:{label} — {state}"


class ProjectRegistrationProduct(models.Model):
    registration = models.ForeignKey(
        ProjectRegistration,
        on_delete=models.CASCADE,
        related_name="product_links",
        verbose_name="Регистрация проекта",
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        related_name="project_registration_links",
        verbose_name="Продукт",
    )
    rank = models.PositiveIntegerField("Ранг", default=1)

    class Meta:
        ordering = ["rank", "id"]
        verbose_name = "Продукт проекта"
        verbose_name_plural = "Продукты проекта"
        unique_together = [("registration", "product")]

    def __str__(self):
        return f"{self.registration.short_uid} — {self.product.short_name} (#{self.rank})"


class WorkVolume(models.Model):
    position = models.PositiveIntegerField(default=0, db_index=True, verbose_name="Позиция")
    project = models.ForeignKey(
        ProjectRegistration,
        on_delete=models.CASCADE,
        related_name="work_items",
        verbose_name="Номер проекта"
    )
    type = models.CharField(max_length=100, blank=True, verbose_name="Тип")
    name = models.CharField(max_length=255, verbose_name="Название")
    asset_name = models.CharField(max_length=255, blank=True, verbose_name="Наименование актива")
    country = models.ForeignKey(
        OKSMCountry,
        verbose_name="Страна",
        on_delete=models.SET_NULL,
        related_name="work_volumes",
        null=True,
        blank=True,
    )
    identifier = models.CharField("Идентификатор", max_length=64, blank=True, default="")
    registration_number = models.CharField(max_length=100, blank=True, verbose_name="Регистрационный номер")
    registration_date = models.DateField("Дата регистрации", null=True, blank=True)
    manager = models.CharField(max_length=255, blank=True, verbose_name="Менеджер проекта")
    scope_key = models.UUIDField("Ключ набора", null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["project__position", "position", "id"]
        verbose_name = "Объем работ"
        verbose_name_plural = "Объем работ"

    def __str__(self):
        return f"{self.project.number if self.project_id else '-'} — {self.name}"

    def save(self, *args, **kwargs):
        if self.project_id:
            self.type = getattr(self.project, "type_short_display", "") or ""
            self.name = getattr(self.project, "name", "") or self.name
        super().save(*args, **kwargs)


def _effective_work_asset_name(work_item):
    return (getattr(work_item, "asset_name", "") or getattr(work_item, "name", "") or "").strip()


class SpecCompositionSection:
    """Раздел проекта SPEC: блок классификатора без строки TypicalSection."""

    is_spec_block = True
    is_system = False
    id = None
    pk = None

    def __init__(self, block, product_id, sort_rank):
        self.service_block = block
        self.service_block_id = block.pk
        self.product_id = product_id
        self.sort_rank = sort_rank
        self.position = sort_rank

    def __getattr__(self, name):
        return getattr(self.service_block, name)


def _project_product_ids(project):
    product_rank_map = dict(getattr(project, "product_rank_map", {}) or {})
    product_ids = list(product_rank_map.keys())
    if not product_ids and getattr(project, "type_id", None):
        product_ids = [project.type_id]
        product_rank_map = {project.type_id: 1}
    return product_ids, product_rank_map


def _project_spec_section_codes(project):
    """Состав SPEC берётся из договора. Если договор не указан — из ТКП.

    Пустой состав указанного договора не подменяется ТКП.
    """
    contract_id = getattr(project, "contract_project_registration_id", None)
    if contract_id:
        contract = getattr(project, "contract_project_registration", None)
        if contract is None:
            from contracts_app.models import ContractProjectRegistration

            contract = ContractProjectRegistration.objects.filter(pk=contract_id).first()
        return document_spec_section_codes(
            contract,
            Product.objects.filter(is_system=True).values_list("id", flat=True),
        ) if contract is not None else []
    proposal_id = getattr(project, "proposal_registration_id", None)
    if not proposal_id:
        return []
    proposal = getattr(project, "proposal_registration", None)
    if proposal is None:
        from proposals_app.models import ProposalRegistration

        proposal = ProposalRegistration.objects.filter(pk=proposal_id).first()
    if proposal is None:
        return []
    return document_spec_section_codes(
        proposal,
        Product.objects.filter(is_system=True).values_list("id", flat=True),
    )


def _ordered_project_sections(project):
    product_ids, product_rank_map = _project_product_ids(project)
    if not product_ids:
        return []
    system_ids = set(
        Product.objects.filter(pk__in=product_ids, is_system=True).values_list("pk", flat=True)
    )
    ordinary_ids = [product_id for product_id in product_ids if product_id not in system_ids]
    sections = []
    if ordinary_ids:
        sections = list(
            TypicalSection.objects
            .filter(product_id__in=ordinary_ids)
            .exclude(models.Q(is_system=True) | models.Q(code__iexact=SYSTEM_DSC_SECTION_CODE))
            .select_related("product", "service_block", "service_block__expertise_dir")
            .order_by("position", "id")
        )
    if system_ids:
        system_product_id = min(system_ids, key=lambda product_id: product_rank_map.get(product_id, 999999))
        blocks = spec_blocks_by_code()
        for index, code in enumerate(_project_spec_section_codes(project), start=1):
            block = blocks.get(code)
            if block is None:
                continue
            sections.append(SpecCompositionSection(block, system_product_id, index))
    sections.sort(
        key=lambda section: (
            product_rank_map.get(section.product_id, 999999),
            1 if getattr(section, "is_spec_block", False) else 0,
            section.position or 0,
            section.id or 0,
        )
    )
    return sections


def _normalize_text_value(value):
    return " ".join(str(value or "").split()).strip()


def _normalize_section_code(section):
    return _normalize_text_value(getattr(section, "code", "")).upper()


def _resolve_executor_assignment(executor_name):
    normalized_name = _normalize_text_value(executor_name)
    if not normalized_name:
        return "", None
    employee = Performer.resolve_employee_from_executor(normalized_name)
    return normalized_name, employee


def _sync_checklist_note_asset_names(project, section_ids, old_asset_name, new_asset_name):
    if not old_asset_name or old_asset_name == new_asset_name or not section_ids:
        return

    from checklists_app.models import ChecklistRequestNote, ChecklistCommentHistory

    source_notes = list(
        ChecklistRequestNote.objects
        .filter(project=project, asset_name=old_asset_name, section_id__in=section_ids)
        .select_related("checklist_item", "section")
    )
    if not source_notes:
        return

    with transaction.atomic():
        for source in source_notes:
            target = ChecklistRequestNote.objects.filter(
                checklist_item=source.checklist_item,
                project=source.project,
                section=source.section,
                asset_name=new_asset_name,
            ).exclude(pk=source.pk).first()

            if target:
                changed = False
                if source.imc_comment and not target.imc_comment:
                    target.imc_comment = source.imc_comment
                    changed = True
                if source.customer_comment and not target.customer_comment:
                    target.customer_comment = source.customer_comment
                    changed = True
                if changed:
                    target.save(update_fields=["imc_comment", "customer_comment", "updated_at"])
                ChecklistCommentHistory.objects.filter(note=source).update(note=target)
                source.delete()
                continue

            source.asset_name = new_asset_name
            source.save(update_fields=["asset_name"])


def _sync_related_asset_name_updates(instance, old_asset_name):
    new_asset_name = _effective_work_asset_name(instance)
    if old_asset_name == new_asset_name:
        return

    performers_qs = Performer.objects.filter(work_item=instance)
    section_ids = list(
        performers_qs.exclude(typical_section_id__isnull=True)
        .values_list("typical_section_id", flat=True)
        .distinct()
    )
    performers_qs.update(asset_name=new_asset_name)

    LegalEntity.objects.filter(
        work_item=instance,
        legal_name=old_asset_name,
    ).update(legal_name=new_asset_name)

    _sync_checklist_note_asset_names(instance.project, section_ids, old_asset_name, new_asset_name)

WorkVolumeItem = WorkVolume

class LegalEntity(models.Model):
    position = models.PositiveIntegerField(default=0, db_index=True, verbose_name="Позиция")
    project = models.ForeignKey(
        ProjectRegistration,
        on_delete=models.CASCADE,
        related_name="legal_entities",
        verbose_name="Проект",
    )
    work_item = models.ForeignKey(
        WorkVolume,
        on_delete=models.CASCADE,
        related_name="legal_entities",
        verbose_name="Наименование актива",
    )

    work_type = models.CharField("Тип", max_length=100, blank=True)
    work_name = models.CharField("Название", max_length=255, blank=True)    
    legal_name = models.CharField("Наименование юридического лица", max_length=255, blank=True)
    country = models.ForeignKey(
        OKSMCountry,
        verbose_name="Страна",
        on_delete=models.SET_NULL,
        related_name="legal_entities",
        null=True,
        blank=True,
    )
    identifier = models.CharField("Идентификатор", max_length=64, blank=True, default="")
    registration_number = models.CharField("Регистрационный номер", max_length=100, blank=True)
    registration_date = models.DateField("Дата регистрации", null=True, blank=True)
    scope_key = models.UUIDField("Ключ набора", null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["project__position", "position", "id"]
        verbose_name = "Юридическое лицо"
        verbose_name_plural = "Юридические лица"

    def __str__(self):
        project_uid = getattr(self.project, "short_uid", "")
        base = self.legal_name or self.registration_number or "юридическое лицо"
        return f"{project_uid} — {base}" if project_uid else base

    def save(self, *args, **kwargs):
        if self.work_item_id:
            self.project = self.work_item.project
            self.work_type = getattr(self.work_item.project, "type_short_display", "") or self.work_item.type or ""
            self.work_name = self.work_item.name or ""
        super().save(*args, **kwargs)


def _sync_project_registration_primary_product(registration_id):
    registration = (
        ProjectRegistration.objects
        .select_related("type")
        .prefetch_related("product_links__product")
        .filter(pk=registration_id)
        .first()
    )
    if not registration:
        return
    primary_product = registration.primary_product
    primary_product_id = getattr(primary_product, "pk", None)
    if registration.type_id != primary_product_id:
        ProjectRegistration.objects.filter(pk=registration.pk).update(type_id=primary_product_id)
        registration.type_id = primary_product_id
        registration.type = primary_product
    type_short_display = registration.type_short_display
    WorkVolume.objects.filter(project_id=registration.pk).update(type=type_short_display)
    LegalEntity.objects.filter(project_id=registration.pk).update(work_type=type_short_display)


@receiver(post_save, sender=Product)
def sync_product_short_name_to_project_related_rows(sender, instance, **kwargs):
    registration_ids = list(
        ProjectRegistrationProduct.objects
        .filter(product_id=instance.pk)
        .values_list("registration_id", flat=True)
        .distinct()
    )
    if not registration_ids:
        registration_ids = list(
            ProjectRegistration.objects
            .filter(type_id=instance.pk)
            .values_list("pk", flat=True)
        )
    for registration_id in registration_ids:
        _sync_project_registration_primary_product(registration_id)


@receiver(post_save, sender=ProjectRegistrationProduct)
def sync_project_registration_products_after_save(sender, instance, **kwargs):
    _sync_project_registration_primary_product(instance.registration_id)


@receiver(post_delete, sender=ProjectRegistrationProduct)
def sync_project_registration_products_after_delete(sender, instance, **kwargs):
    if instance.registration_id:
        _sync_project_registration_primary_product(instance.registration_id)


@receiver(post_delete, sender=ProjectRegistration)
def refresh_project_registration_sequences_after_delete(sender, instance, **kwargs):
    ProjectRegistration.refresh_number_sequences([instance.number])


def _primary_legal_sibling(instance):
    if not instance.scope_key:
        return None
    return (
        LegalEntity.objects
        .filter(work_item__scope_key=instance.scope_key)
        .exclude(work_item_id=instance.pk)
        .exclude(scope_key__isnull=True)
        .order_by("position", "id")
        .first()
    )


@receiver(post_save, sender=WorkVolume)
def ensure_primary_legal_entity(sender, instance, created, **kwargs):
    if not created or not instance.project_id or getattr(instance, "_skip_primary_legal", False):
        return
    if instance.legal_entities.exists():
        return
    sibling = _primary_legal_sibling(instance)
    if sibling is not None:
        LegalEntity.objects.create(
            project=instance.project,
            work_item=instance,
            work_type=instance.type or "",
            work_name=instance.name or "",
            legal_name=sibling.legal_name,
            country=sibling.country,
            identifier=sibling.identifier,
            registration_number=sibling.registration_number,
            registration_date=sibling.registration_date,
            scope_key=sibling.scope_key,
            position=sibling.position,
        )
        return
    max_pos = (
        LegalEntity.objects
        .filter(project_id=instance.project_id)
        .aggregate(max_pos=Max("position"))
        .get("max_pos") or 0
    )
    LegalEntity.objects.create(
        project=instance.project,
        work_item=instance,
        work_type=instance.type or "",
        work_name=instance.name or "",
        legal_name=instance.asset_name or instance.name or "",
        country=instance.country,
        identifier=instance.identifier,
        registration_number=instance.registration_number,
        registration_date=instance.registration_date,
        scope_key=uuid.uuid4(),
        position=max_pos + 1,
    )


@receiver(pre_save, sender=WorkVolume)
def remember_previous_work_state(sender, instance, **kwargs):
    if not instance.pk:
        return
    previous = (
        WorkVolume.objects
        .filter(pk=instance.pk)
        .values("asset_name", "name")
        .first()
    )
    if previous:
        previous_asset = (previous.get("asset_name") or previous.get("name") or "").strip()
        instance._old_effective_asset_name = previous_asset


def _ensure_performer_rows_for_work_item(instance, catalog_sections=True):
    if not instance.project_id:
        return

    project_manager_name = _normalize_text_value(getattr(instance.project, "project_manager", ""))
    project_coordinator_name = _normalize_text_value(getattr(instance.project, "project_coordinator", ""))
    manager_name = _normalize_text_value(instance.manager)

    sections = _ordered_project_sections(instance.project)
    if not catalog_sections:
        sections = [section for section in sections if getattr(section, "is_spec_block", False)]
    if not sections:
        return

    from group_app.expertise_management import ExpertiseAssignmentIndex

    direction_ids = {s.expertise_dir_id for s in sections if s.expertise_dir_id}
    assignment_index = ExpertiseAssignmentIndex(direction_ids)
    project_group_member = getattr(instance.project, "group_member", None)
    dept_head_map = {}
    for direction_id in direction_ids:
        head = assignment_index.operation_head(direction_id, project_group_member)
        if head is not None:
            dept_head_map[direction_id] = head

    # Pre-fetch expert profiles with grades for all department heads
    from experts_app.models import ExpertProfile
    head_employee_ids = [emp.pk for emp in dept_head_map.values()]
    expert_profile_map = {}
    if head_employee_ids:
        for p in ExpertProfile.objects.select_related("grade").filter(employee_id__in=head_employee_ids):
            expert_profile_map[p.employee_id] = p

    # Pre-fetch tariffs for all sections of the ranked product set
    from policy_app.models import Tariff, Grade
    tariff_map = {}
    tariff_hours_map = {}
    catalog_section_ids = [section.id for section in sections if section.id]
    for t in Tariff.objects.filter(section_id__in=catalog_section_ids):
        tariff_map[t.section_id] = float(t.base_rate_vpm)
        tariff_hours_map[t.section_id] = t.service_hours or 0

    # Pre-fetch base-rate hourly rates per OrgUnit (direction)
    base_hourly_rate_map = {}
    for bg in (
        Grade.objects
        .filter(is_base_rate=True, hourly_rate__isnull=False)
        .select_related("created_by__employee_profile")
    ):
        emp = getattr(bg.created_by, "employee_profile", None)
        if emp and emp.department_id:
            base_hourly_rate_map[emp.department_id] = float(bg.hourly_rate)

    # Pre-fetch living wages
    import math
    from classifiers_app.models import LivingWage
    today = timezone.now().date()
    living_wage_map = {}
    for w in (
        LivingWage.objects
        .filter(
            models.Q(approval_date__lte=today),
            models.Q(expiry_date__isnull=True) | models.Q(expiry_date__gte=today),
        )
        .order_by("-approval_date")
    ):
        key = (w.country_id, w.region_id)
        if key not in living_wage_map:
            living_wage_map[key] = float(w.amount)

    next_position = (
        Performer.objects
        .filter(registration=instance.project)
        .aggregate(max_pos=Max("position"))
        .get("max_pos") or 0
    )
    asset_name = instance.asset_name or instance.name or ""
    existing_section_ids_for_asset = set(
        Performer.objects
        .filter(
            registration=instance.project,
            asset_name=asset_name,
            typical_section__isnull=False,
        )
        .values_list("typical_section_id", flat=True)
    )
    existing_block_ids_for_asset = set(
        Performer.objects
        .filter(registration=instance.project, service_block__isnull=False)
        .filter(models.Q(work_item=instance) | models.Q(asset_name=asset_name))
        .values_list("service_block_id", flat=True)
    )

    rub = (
        OKVCurrency.objects
        .filter(
            models.Q(approval_date__isnull=True) | models.Q(approval_date__lte=today),
            models.Q(expiry_date__isnull=True) | models.Q(expiry_date__gte=today),
            code_alpha="RUB",
        )
        .first()
    )

    from .system_performer_groups import (
        PROJECT_COORDINATOR_SPECIALTY,
        PROJECT_MANAGER_SPECIALTY,
        section_system_specialty,
    )

    performers = []
    for section in sections:
        is_spec_block = getattr(section, "is_spec_block", False)
        if is_spec_block:
            if section.service_block_id in existing_block_ids_for_asset:
                continue
        elif section.id in existing_section_ids_for_asset:
            continue
        section_code = _normalize_section_code(section)
        if section_code == "PRJ" and project_manager_name == manager_name:
            continue

        next_position += 1

        executor_name = ""
        employee_obj = None
        grade_value = ""
        grade_name_value = ""
        estimated_costs_value = None
        agreed_amount_value = None

        specialty_name = section_system_specialty(section)
        if specialty_name == PROJECT_MANAGER_SPECIALTY or section_code == "PRD":
            executor_name, employee_obj = _resolve_executor_assignment(project_manager_name)
        elif specialty_name == PROJECT_COORDINATOR_SPECIALTY or section_code == "CRD":
            executor_name, employee_obj = _resolve_executor_assignment(project_coordinator_name)
        elif section_code == "PRJ":
            executor_name, employee_obj = _resolve_executor_assignment(manager_name)
        elif section.expertise_dir_id:
            head = dept_head_map.get(section.expertise_dir_id)
            if head:
                parts = [
                    head.user.last_name.strip(),
                    head.user.first_name.strip(),
                    head.patronymic.strip(),
                ]
                executor_name = " ".join(p for p in parts if p)
                employee_obj = head

                profile = expert_profile_map.get(head.pk)
                if profile and profile.grade:
                    g = profile.grade
                    grade_name_value = g.grade_ru or g.grade_en or ""
                    q = g.qualification or 0
                    lvl = g.qualification_levels or 5
                    grade_value = f"{q}/{lvl}"

                    base_rate_share = 0 if g.is_base_rate else (g.base_rate_share or 0)
                    Y = base_rate_share / 100
                    pricing_method = ""
                    if section.expertise_dir_id:
                        pricing_method = section.expertise_dir.pricing_method or ""

                    if pricing_method == "vpm":
                        if profile.country_id and profile.region_id:
                            Z = living_wage_map.get((profile.country_id, profile.region_id))
                            X = tariff_map.get(section.id)
                            if Z is not None and X is not None:
                                result = math.ceil((Z * X * (1 + Y)) / 1000) * 1000
                                estimated_costs_value = Decimal(str(result))
                                agreed_amount_value = estimated_costs_value
                    else:
                        rate_unit = assignment_index.operation_unit(
                            section.expertise_dir_id,
                            project_group_member,
                        )
                        Z = base_hourly_rate_map.get(rate_unit.pk) if rate_unit is not None else None
                        X = tariff_hours_map.get(section.id)
                        if Z is not None and X is not None and X > 0:
                            result = math.ceil((Z * X * (1 + Y)) / 1000) * 1000
                            estimated_costs_value = Decimal(str(result))
                            agreed_amount_value = estimated_costs_value

        performers.append(
            Performer(
                work_item=instance,
                registration=instance.project,
                asset_name=asset_name,
                typical_section=None if is_spec_block else section,
                service_block=section.service_block if is_spec_block else None,
                position=next_position,
                currency=rub,
                prepayment=50,
                final_payment=50,
                executor=executor_name,
                employee=employee_obj,
                grade=grade_value,
                grade_name=grade_name_value,
                estimated_costs=estimated_costs_value,
                agreed_amount=agreed_amount_value,
            )
        )

    if performers:
        Performer.objects.bulk_create(performers)


@receiver(post_save, sender=WorkVolume)
def ensure_performer_rows(sender, instance, created, **kwargs):
    if not created and instance.project_id:
        old_asset_name = getattr(instance, "_old_effective_asset_name", None)
        if old_asset_name is not None:
            _sync_related_asset_name_updates(instance, old_asset_name)
    _ensure_performer_rows_for_work_item(instance, catalog_sections=created)


@receiver(post_save, sender=WorkVolume)
def sync_related_asset_name_updates(sender, instance, created, **kwargs):
    if created or not instance.project_id:
        return
    old_asset_name = getattr(instance, "_old_effective_asset_name", None)
    if old_asset_name is None:
        return
    _sync_related_asset_name_updates(instance, old_asset_name)

class Performer(models.Model):
    class ParticipationResponse(models.TextChoices):
        CONFIRMED = "confirmed", "Подтверждаю участие"
        DECLINED = "declined", "Не готов(а) участвовать"

    class InfoApprovalStatus(models.TextChoices):
        NOT_APPROVED = "not_approved", "Не согласован"
        APPROVED = "approved", "Согласован"

    position = models.PositiveIntegerField(default=1, db_index=True)

    work_item = models.ForeignKey(
        WorkVolume,
        on_delete=models.CASCADE,
        related_name="performers",
        null=True,
        blank=True,
        verbose_name="Строка объема услуг",
    )

    registration = models.ForeignKey(
        ProjectRegistration,
        on_delete=models.CASCADE,
        related_name="performers",
        verbose_name="Регистрация проекта",
    )

    asset_name = models.CharField("Актив", max_length=255, blank=True, default="")
    executor = models.CharField("Исполнитель", max_length=255, blank=True, default="")
    employee = models.ForeignKey(
        "users_app.Employee",
        on_delete=models.SET_NULL,
        related_name="performers",
        verbose_name="Сотрудник",
        null=True,
        blank=True,
    )
    grade = models.CharField("Грейд (уровень)", max_length=50, blank=True, default="")
    grade_name = models.CharField("Грейд (наименование)", max_length=255, blank=True, default="")
    currency = models.ForeignKey(
        "classifiers_app.OKVCurrency",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="Валюта",
        related_name="performers",
    )

    typical_section = models.ForeignKey(
        TypicalSection,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        verbose_name="Типовой раздел",
        related_name="performer_items",
    )
    service_block = models.ForeignKey(
        ServiceBlockClassifier,
        null=True, blank=True,
        on_delete=models.SET_NULL,
        verbose_name="Блок услуг спецпроекта",
        related_name="spec_performer_items",
    )

    @property
    def work_section(self):
        return self.typical_section or self.service_block

    @property
    def work_section_key(self):
        if self.typical_section_id:
            return str(self.typical_section_id)
        if self.service_block_id:
            return f"block-{self.service_block_id}"
        return ""

    actual_costs = models.DecimalField("Фактические затраты", max_digits=12, decimal_places=2, null=True, blank=True)
    estimated_costs = models.DecimalField("Расчетные затраты", max_digits=12, decimal_places=2, null=True, blank=True)
    agreed_amount = models.DecimalField("Согласованная сумма", max_digits=12, decimal_places=2, null=True, blank=True)
    work_hours = models.PositiveIntegerField("Количество часов работы", null=True, blank=True)
    prepayment = models.DecimalField("Аванс", max_digits=12, decimal_places=2, null=True, blank=True)
    final_payment = models.DecimalField("Окон. платеж", max_digits=12, decimal_places=2, null=True, blank=True)

    contract_group_member = models.ForeignKey(
        GroupMember,
        verbose_name="Группа договора",
        on_delete=models.SET_NULL,
        related_name="contract_performers",
        null=True,
        blank=True,
    )
    contract_number = models.CharField("Номер договора", max_length=100, blank=True, default="")
    participation_request_sent_at = models.DateTimeField("Дата отправки запроса", null=True, blank=True)
    participation_deadline_at = models.DateTimeField("Срок подтверждения", null=True, blank=True)
    participation_batch_id = models.UUIDField("ID батча подтверждения участия", null=True, blank=True, db_index=True)
    display_group_id = models.UUIDField(
        "Визуальная группа исполнителей",
        null=True,
        blank=True,
        db_index=True,
    )
    participation_response = models.CharField(
        "Ответ на запрос",
        max_length=20,
        choices=ParticipationResponse.choices,
        blank=True,
        default="",
    )
    participation_response_at = models.DateTimeField("Дата ответа на запрос", null=True, blank=True)

    info_request_sent_at = models.DateTimeField("Дата отправки запроса согласования", null=True, blank=True)
    info_request_deadline_at = models.DateTimeField("Срок согласования", null=True, blank=True)
    info_approval_status = models.CharField(
        "Статус согласования",
        max_length=20,
        choices=InfoApprovalStatus.choices,
        blank=True,
        default="",
    )
    info_approval_at = models.DateTimeField("Дата ответа на запрос согласования", null=True, blank=True)
    advance_payment_request_sent_at = models.DateTimeField(
        "Дата отправки заявки на аванс",
        null=True,
        blank=True,
    )
    advance_payment_request_number = models.PositiveIntegerField(
        "Номер заявки на аванс",
        null=True,
        blank=True,
    )
    advance_payment_request_sender = models.CharField(
        "Отправитель заявки на аванс",
        max_length=255,
        blank=True,
        default="",
    )
    final_payment_request_sent_at = models.DateTimeField(
        "Дата отправки заявки на окончательный платёж",
        null=True,
        blank=True,
    )
    final_payment_request_number = models.PositiveIntegerField(
        "Номер заявки на окончательный платёж",
        null=True,
        blank=True,
    )
    final_payment_request_sender = models.CharField(
        "Отправитель заявки на окончательный платёж",
        max_length=255,
        blank=True,
        default="",
    )
    advance_payment_paid = models.BooleanField("Аванс оплачен", default=False)
    advance_payment_paid_at = models.DateTimeField(
        "Дата изменения оплаты аванса",
        null=True,
        blank=True,
    )
    final_payment_paid = models.BooleanField("Окончательный платёж оплачен", default=False)
    final_payment_paid_at = models.DateTimeField(
        "Дата изменения оплаты окончательного платежа",
        null=True,
        blank=True,
    )

    contract_sent_at = models.DateTimeField("Дата отправки проекта договора", null=True, blank=True)
    contract_deadline_at = models.DateTimeField("Срок подписания договора", null=True, blank=True)
    contract_signing_date = models.DateTimeField("Дата подписания", null=True, blank=True)
    contract_conclusion_status = models.CharField("Статус заключения договора", max_length=100, blank=True, default="")
    contract_signing_note = models.CharField("Подписание", max_length=255, blank=True, default="")
    contract_term = models.CharField("Срок договора", max_length=255, blank=True, default="")
    contract_file = models.CharField("Файл договора", max_length=500, blank=True, default="")
    contract_batch_id = models.UUIDField("ID батча договора", null=True, blank=True, db_index=True)
    contract_is_addendum = models.BooleanField("Доп. соглашение", default=False)
    contract_addendum_number = models.PositiveIntegerField("Номер доп. соглашения", null=True, blank=True)
    contract_project_created = models.BooleanField("Проект договора создан", default=False)
    contract_project_created_at = models.DateTimeField("Дата создания проекта договора", null=True, blank=True)
    contract_project_link = models.URLField("Ссылка на проект договора", blank=True, default="")
    contract_project_folder_link = models.URLField("Ссылка на папку проекта договора", blank=True, default="")
    contract_project_disk_folder = models.CharField("Папка проекта на Яндекс.Диске", max_length=500, blank=True, default="")
    contract_project_file_id = models.CharField("Идентификатор проекта договора в Nextcloud", max_length=64, blank=True, default="")
    contract_project_folder_file_id = models.CharField("Идентификатор папки проекта договора в Nextcloud", max_length=64, blank=True, default="")
    contract_pdf_file = models.CharField("Файл договора PDF", max_length=500, blank=True, default="")
    contract_pdf_link = models.URLField("Ссылка на PDF договора", max_length=500, blank=True, default="")
    contract_pdf_file_id = models.CharField("Идентификатор PDF договора в Nextcloud", max_length=64, blank=True, default="")
    contract_signed_pdf_file = models.CharField("Подписанный договор", max_length=500, blank=True, default="")
    contract_signed_pdf_link = models.URLField("Ссылка на подписанный договор", max_length=500, blank=True, default="")
    contract_signed_pdf_file_id = models.CharField("Идентификатор подписанного договора в Nextcloud", max_length=64, blank=True, default="")
    contract_date = models.DateField("Дата договора", null=True, blank=True)

    contract_employee_scan = models.FileField("Скан с подписью сотрудника", upload_to="contract_employee_scans/", blank=True, default="")
    contract_scan_document = models.CharField("Скан договора", max_length=500, blank=True, default="")
    contract_upload_date = models.DateTimeField("Дата загрузки", null=True, blank=True)
    contract_send_date = models.DateTimeField("Дата отправки", null=True, blank=True)
    contract_employee_scan_link = models.URLField("Ссылка на скан сотрудника", max_length=500, blank=True, default="")
    contract_signed_scan = models.CharField("Скан подписанного договора", max_length=500, blank=True, default="")
    contract_signed_scan_file = models.FileField("Файл подписанного договора", upload_to="contract_signed_scans/", blank=True, default="")
    contract_signed_scan_upload_date = models.DateTimeField("Дата загрузки подписанного договора", null=True, blank=True)
    contract_signed_scan_link = models.URLField("Ссылка на подписанный договор", max_length=500, blank=True, default="")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._original_employee_id = self.__dict__.get("employee_id")
        self._original_executor = self.__dict__.get("executor", "")

    class Meta:
        ordering = ["position", "id"]
        verbose_name = "Исполнитель"
        verbose_name_plural = "Исполнители"

    def __str__(self):
        num = getattr(self.registration, "number", "") or ""
        grp = getattr(self.registration, "group_display", "") or ""
        return f"{num} {grp} — {self.executor or 'исполнитель'}"

    @staticmethod
    def employee_full_name(employee):
        if not employee:
            return ""
        parts = [
            (getattr(getattr(employee, "user", None), "last_name", "") or "").strip(),
            (getattr(getattr(employee, "user", None), "first_name", "") or "").strip(),
            (getattr(employee, "patronymic", "") or "").strip(),
        ]
        return " ".join(part for part in parts if part).strip()

    @classmethod
    def resolve_employee_from_executor(cls, executor):
        normalized_executor = " ".join(str(executor or "").split()).strip()
        if not normalized_executor:
            return None
        from users_app.models import Employee

        for employee in Employee.objects.select_related("user").all():
            if cls.employee_full_name(employee) == normalized_executor:
                return employee
        return None

    def save(self, *args, **kwargs):
        normalized_executor = " ".join(str(self.executor or "").split()).strip()
        if normalized_executor:
            self.executor = normalized_executor
            resolved_employee = self.resolve_employee_from_executor(normalized_executor)
            if resolved_employee:
                self.employee = resolved_employee
        elif self.employee_id:
            self.executor = self.employee_full_name(self.employee)
        if (
            self.pk
            and self._original_employee_id is not None
            and self.employee_id != self._original_employee_id
        ):
            if self.participation_request_sent_at and self.participation_response:
                PerformerParticipationSnapshot.objects.create(
                    performer=self,
                    executor_name=self._original_executor or self.executor,
                    employee_id=self._original_employee_id,
                    request_sent_at=self.participation_request_sent_at,
                    deadline_at=self.participation_deadline_at,
                    response=self.participation_response,
                    response_at=self.participation_response_at,
                )
            self.participation_request_sent_at = None
            self.participation_deadline_at = None
            self.participation_response = ""
            self.participation_response_at = None
            self.participation_batch_id = None
        if self.prepayment is not None:
            self.final_payment = Decimal("100") - Decimal(str(self.prepayment))
        super().save(*args, **kwargs)
        self._original_employee_id = self.employee_id
        self._original_executor = self.executor

    @property
    def section_product_short_display(self):
        section = getattr(self, "typical_section", None)
        if not section:
            return ""
        product = getattr(section, "product", None)
        if not product:
            return ""
        return (getattr(product, "short_name", "") or str(product or "")).strip()

    @property
    def participation_response_status(self):
        if not self.participation_deadline_at:
            return ""
        if self.participation_response_at:
            return "Просрочено" if self.participation_response_at > self.participation_deadline_at else "В срок"
        if timezone.now() > self.participation_deadline_at:
            return "Просрочено"
        return ""

    @property
    def info_response_status(self):
        if not self.info_request_deadline_at:
            return ""
        if self.info_approval_at:
            return "Просрочено" if self.info_approval_at > self.info_request_deadline_at else "В срок"
        if timezone.now() > self.info_request_deadline_at:
            return "Просрочено"
        return ""

    @property
    def contract_term_days(self):
        if not self.contract_date or not getattr(self.registration, "deadline", None):
            return None
        return (self.registration.deadline - self.contract_date).days

    @property
    def contract_response_status(self):
        if not self.contract_deadline_at:
            return ""
        if self.contract_signing_date:
            return "Просрочено" if self.contract_signing_date > self.contract_deadline_at else "В срок"
        if timezone.now() > self.contract_deadline_at:
            return "Просрочено"
        return ""


class PerformerSystemGroupState(models.Model):
    """Визуальная группа системной специальности многоэтапного проекта."""

    project_number = models.PositiveIntegerField("Номер проекта", db_index=True)
    group_label = models.CharField("Группа", max_length=64, blank=True, default="")
    specialty_name = models.CharField("Специальность", max_length=255)
    display_group_id = models.UUIDField(
        "Визуальная группа",
        null=True,
        blank=True,
        db_index=True,
    )
    split_by_user = models.BooleanField("Разъединено пользователем", default=False)

    class Meta:
        verbose_name = "Группа системной специальности"
        verbose_name_plural = "Группы системных специальностей"
        constraints = [
            models.UniqueConstraint(
                fields=["project_number", "group_label", "specialty_name"],
                name="ux_performer_system_group_state",
            )
        ]

    def __str__(self):
        return f"{self.project_number} {self.group_label} — {self.specialty_name}"


class PaymentRequestPerformer(Performer):
    class Meta:
        proxy = True
        verbose_name = "Заявка на оплату"
        verbose_name_plural = "Заявки на оплату"


def _sync_project_gantt_for_registration(registration_id):
    if not registration_id:
        return
    from projects_app.services.schedule_sync import sync_project_gantt_by_id

    sync_project_gantt_by_id(registration_id)


@receiver(post_save, sender=WorkVolume)
def sync_project_gantt_after_work_volume_save(sender, instance, **kwargs):
    _sync_project_gantt_for_registration(instance.project_id)


@receiver(post_delete, sender=WorkVolume)
def sync_project_gantt_after_work_volume_delete(sender, instance, **kwargs):
    _sync_project_gantt_for_registration(instance.project_id)


@receiver(post_save, sender=Performer)
def sync_project_gantt_after_performer_save(sender, instance, **kwargs):
    _sync_project_gantt_for_registration(instance.registration_id)


@receiver(post_save, sender=PaymentRequestPerformer)
def sync_project_gantt_after_payment_request_save(sender, instance, **kwargs):
    _sync_project_gantt_for_registration(instance.registration_id)


@receiver(post_delete, sender=Performer)
def sync_project_gantt_after_performer_delete(sender, instance, **kwargs):
    _sync_project_gantt_for_registration(instance.registration_id)


@receiver(post_delete, sender=PaymentRequestPerformer)
def sync_project_gantt_after_payment_request_delete(sender, instance, **kwargs):
    _sync_project_gantt_for_registration(instance.registration_id)


class PaymentRequestCounter(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    last_number = models.PositiveIntegerField("Последний номер заявки", default=0)

    class Meta:
        verbose_name = "Счётчик заявок на оплату"
        verbose_name_plural = "Счётчик заявок на оплату"

    def __str__(self):
        return f"№{self.last_number}"


class PerformerParticipationSnapshot(models.Model):
    """Snapshot of participation data preserved when the executor changes on a Performer."""

    performer = models.ForeignKey(
        Performer,
        on_delete=models.CASCADE,
        related_name="participation_snapshots",
        verbose_name="Исполнитель",
    )
    executor_name = models.CharField("Исполнитель (ФИО)", max_length=255)
    employee = models.ForeignKey(
        "users_app.Employee",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="participation_snapshots",
        verbose_name="Сотрудник",
    )
    request_sent_at = models.DateTimeField("Дата отправки запроса", null=True, blank=True)
    deadline_at = models.DateTimeField("Срок подтверждения", null=True, blank=True)
    response = models.CharField(
        "Ответ на запрос",
        max_length=20,
        choices=Performer.ParticipationResponse.choices,
        blank=True,
        default="",
    )
    response_at = models.DateTimeField("Дата ответа", null=True, blank=True)

    class Meta:
        ordering = ["request_sent_at", "id"]
        verbose_name = "Снимок подтверждения участия"
        verbose_name_plural = "Снимки подтверждений участия"

    def __str__(self):
        return f"Snapshot {self.pk}: {self.executor_name} → {self.get_response_display() or '—'}"

    @property
    def response_status(self):
        if not self.deadline_at:
            return ""
        if self.response_at:
            return "Просрочено" if self.response_at > self.deadline_at else "В срок"
        if timezone.now() > self.deadline_at:
            return "Просрочено"
        return ""


class RegistrationWorkspaceFolder(models.Model):
    ROLE_EMPTY = ""
    ROLE_IMC_ID = "imc_id"
    ROLE_CUSTOMER_ID = "customer_id"
    ROLE_REPORTS = "reports"
    ROLE_CHOICES = [
        (ROLE_EMPTY, ""),
        (ROLE_IMC_ID, "ИД IMC Montan"),
        (ROLE_CUSTOMER_ID, "ИД Заказчика"),
        (ROLE_REPORTS, "Отчеты"),
    ]
    NON_EMPTY_ROLES = (ROLE_IMC_ID, ROLE_CUSTOMER_ID, ROLE_REPORTS)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="workspace_folders",
    )
    level = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(3)],
    )
    name = models.CharField(max_length=255)
    position = models.PositiveIntegerField(default=0)
    role = models.CharField(
        "Роль",
        max_length=32,
        blank=True,
        default=ROLE_EMPTY,
        choices=ROLE_CHOICES,
    )

    class Meta:
        ordering = ["position"]

    def __str__(self):
        return f"L{self.level}: {self.name}"


class PerformerReportUpload(models.Model):
    """Загруженный отчёт исполнителя: один файл на раздел или на все разделы сразу."""

    registration = models.ForeignKey(
        ProjectRegistration,
        on_delete=models.CASCADE,
        related_name="report_uploads",
        verbose_name="Проект",
    )
    executor = models.CharField("Исполнитель", max_length=255, blank=True, default="")
    asset_name = models.CharField("Актив", max_length=255, blank=True, default="")
    performer = models.ForeignKey(
        Performer,
        on_delete=models.CASCADE,
        related_name="report_uploads",
        verbose_name="Строка исполнителя",
        null=True,
        blank=True,
    )
    is_all_sections = models.BooleanField("Все разделы", default=False, db_index=True)
    is_full_report = models.BooleanField("Весь отчет", default=False, db_index=True)
    file_name = models.CharField("Имя файла", max_length=500, blank=True, default="")
    file_link = models.URLField("Ссылка на файл", max_length=2000, blank=True, default="")
    cloud_path = models.CharField("Путь в облаке", max_length=2048, blank=True, default="")
    check_file_name = models.CharField("Имя файла проверки", max_length=500, blank=True, default="")
    check_file_link = models.URLField("Ссылка на файл проверки", max_length=2000, blank=True, default="")
    check_cloud_path = models.CharField("Путь файла проверки", max_length=2048, blank=True, default="")
    uploaded_at = models.DateTimeField("Дата загрузки", null=True, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="performer_report_uploads",
        null=True,
        blank=True,
        verbose_name="Загрузил",
    )
    sent_at = models.DateTimeField("Дата отправки", null=True, blank=True)
    sent_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name="performer_report_sends",
        null=True,
        blank=True,
        verbose_name="Отправил",
    )
    version = models.PositiveIntegerField("Версия", default=0, db_index=True)

    class CheckStatus(models.TextChoices):
        IDLE = "", "—"
        RUNNING = "running", "Проверяется"
        DONE = "done", "Проверено"
        ERROR = "error", "Ошибка"

    check_status = models.CharField(
        "Статус проверки",
        max_length=16,
        choices=CheckStatus.choices,
        blank=True,
        default="",
        db_index=True,
    )
    check_finding_count = models.PositiveIntegerField("Замечаний", default=0)
    check_error = models.TextField("Ошибка проверки", blank=True, default="")
    checked_at = models.DateTimeField("Дата проверки", null=True, blank=True)
    check_claim = models.CharField(
        "Владелец проверки",
        max_length=64,
        blank=True,
        default="",
    )
    check_heartbeat_at = models.DateTimeField("Пульс проверки", null=True, blank=True)
    check_attempts = models.PositiveIntegerField("Попытки проверки", default=0)
    check_macro_index = models.PositiveIntegerField("Текущий макрос", default=0)
    check_macro_total = models.PositiveIntegerField("Макросов в проверке", default=0)
    check_macro_name = models.CharField(
        "Текущий макрос",
        max_length=255,
        blank=True,
        default="",
    )
    check_finding_by_author = models.JSONField(
        "Замечания по авторам",
        default=dict,
        blank=True,
    )
    check_finding_correction = models.JSONField(
        "Корректировка замечаний",
        null=True,
        blank=True,
        default=None,
    )
    review_step = models.CharField("Шаг проверки", max_length=8, blank=True, default="")
    review_phase = models.CharField("Фаза шага", max_length=8, blank=True, default="")
    status_changed_at = models.DateTimeField("Дата статуса", null=True, blank=True)
    review_file_name = models.CharField("Имя файла замечаний", max_length=500, blank=True, default="")
    review_file_link = models.URLField("Ссылка на файл замечаний", max_length=2000, blank=True, default="")
    review_cloud_path = models.CharField("Путь файла замечаний", max_length=2048, blank=True, default="")
    step_revision = models.BooleanField("Файл шага проверки", default=False)

    class Meta:
        verbose_name = "Загрузка отчёта исполнителя"
        verbose_name_plural = "Загрузки отчётов исполнителей"
        constraints = [
            models.UniqueConstraint(
                fields=["registration", "executor", "asset_name", "version"],
                condition=models.Q(is_all_sections=True, is_full_report=False),
                name="uniq_report_upload_all_sections_version",
            ),
            models.UniqueConstraint(
                fields=["performer", "version"],
                condition=models.Q(is_all_sections=False, is_full_report=False, performer__isnull=False),
                name="uniq_report_upload_section_version",
            ),
            models.UniqueConstraint(
                fields=["registration", "asset_name", "version"],
                condition=models.Q(is_full_report=True),
                name="uniq_report_upload_full_report_version",
            ),
        ]

    @property
    def version_label(self):
        return f"{int(self.version):02d}"

    @property
    def check_progress_label(self) -> str:
        return format_report_check_progress(
            self.check_macro_index,
            self.check_macro_total,
            self.check_macro_name,
        )

    def __str__(self):
        if self.is_full_report:
            scope = f"весь отчет / {self.asset_name}"
        elif self.is_all_sections:
            scope = "все разделы"
        else:
            scope = f"исполнитель {self.performer_id}"
        return f"Отчёт {self.registration_id}: {scope} v{self.version_label}"


def format_report_check_progress(index, total, name) -> str:
    """«12/24 (50%) Название»: доля — номер текущего шага к числу макросов проверки.

    Номер 0 — подготовка до первого макроса. Без общего числа остаётся только подпись этапа.
    """
    name = (name or "").strip()
    if not name:
        return ""
    index = int(index or 0)
    total = int(total or 0)
    if total <= 0:
        return name
    percent = (index * 100 + total // 2) // total
    return f"{index}/{total} ({percent}%) {name}"


class ReportMacro(models.Model):
    """Строка каталога проверки отчёта: Python-макрос или навык DHS."""

    class CheckKind(models.TextChoices):
        MACRO = "macro", "Макрос"
        SKILL = "skill", "Навык"

    class ProcessingMode(models.TextChoices):
        CHUNKS = "chunks", "Фрагменты"
        AGENT = "agent", "Агент"

    TEMPERATURE_CHOICES = (
        ("", "По умолчанию"),
        ("0", "0"),
        ("0.1", "0.1"),
        ("0.2", "0.2"),
        ("0.3", "0.3"),
        ("0.5", "0.5"),
        ("0.7", "0.7"),
        ("1", "1"),
    )

    course = models.CharField("Курс", max_length=4, blank=True, default="")
    section = models.CharField("Секция", max_length=2, blank=True, default="")
    part = models.CharField("Раздел", max_length=2, blank=True, default="")
    number = models.CharField("Номер", max_length=2, blank=True, default="")
    name = models.CharField("Название", max_length=255)
    description = models.CharField("Описание", max_length=500, blank=True, default="")
    check_kind = models.CharField(
        "Вид проверки",
        max_length=16,
        choices=CheckKind.choices,
        default=CheckKind.MACRO,
        db_index=True,
    )
    skill_name = models.CharField("Наименование навыка DHS", max_length=255, blank=True, default="")
    model_id = models.CharField("Модель", max_length=255, blank=True, default="")
    reasoning_effort = models.CharField(
        "Уровень рассуждений",
        max_length=16,
        blank=True,
        default="",
    )
    temperature = models.CharField(
        "Температура",
        max_length=8,
        blank=True,
        default="",
        choices=TEMPERATURE_CHOICES,
    )
    disable_tools = models.BooleanField(
        "Без инструментов",
        default=False,
    )
    processing_mode = models.CharField(
        "Режим обработки",
        max_length=32,
        choices=ProcessingMode.choices,
        default=ProcessingMode.CHUNKS,
    )
    validation_model_id = models.CharField(
        "Модель валидации",
        max_length=255,
        blank=True,
        default="",
    )
    validation_reasoning_effort = models.CharField(
        "Уровень рассуждений валидации",
        max_length=16,
        blank=True,
        default="",
    )
    validation_temperature = models.CharField(
        "Температура валидации",
        max_length=8,
        blank=True,
        default="",
        choices=TEMPERATURE_CHOICES,
    )
    code = models.TextField("Код", blank=True, default="")
    position = models.PositiveIntegerField(default=0, db_index=True, verbose_name="Позиция")

    class Meta:
        ordering = ["position", "id"]
        verbose_name = "Макрос проверки отчёта"
        verbose_name_plural = "Макросы проверки отчётов"
        constraints = [
            models.UniqueConstraint(
                fields=["course", "section", "part", "number"],
                condition=(
                    ~models.Q(course="")
                    & ~models.Q(section="")
                    & ~models.Q(part="")
                    & ~models.Q(number="")
                ),
                name="uniq_report_macro_code",
            ),
        ]

    def __str__(self):
        return self.display_label or self.name

    @property
    def display_code(self) -> str:
        from .report_macro_code import format_macro_code

        return format_macro_code(self.course, self.section, self.part, self.number)

    @property
    def display_label(self) -> str:
        from .report_macro_code import format_macro_label

        return format_macro_label(
            self.course,
            self.section,
            self.part,
            self.number,
            self.name,
        )


def default_report_review_order():
    return ["ai"]


class ReportReviewEntry(models.Model):
    """Отдельная строка ручного шага над строкой файла."""

    upload = models.ForeignKey(
        PerformerReportUpload,
        on_delete=models.CASCADE,
        related_name="review_entries",
        verbose_name="Файл",
    )
    basis_entry = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="next_entries",
        verbose_name="Файл предыдущего шага",
    )
    step = models.CharField("Шаг", max_length=8, blank=True, default="")
    phase = models.CharField("Фаза", max_length=8, blank=True, default="")
    settled = models.BooleanField("Шаг закрыт файлом", default=False)
    review_file_name = models.CharField("Имя файла замечаний", max_length=500, blank=True, default="")
    review_file_link = models.URLField("Ссылка на файл замечаний", max_length=2000, blank=True, default="")
    review_cloud_path = models.CharField("Путь файла замечаний", max_length=2048, blank=True, default="")
    comment_count = models.PositiveIntegerField("Примечаний", default=0)
    remarks_notice_pending = models.BooleanField("Замечания ещё не отправлены", default=False)
    appealed_at = models.DateTimeField("Апелляция замечаний ИИ", null=True, blank=True)
    created_at = models.DateTimeField("Дата статуса", auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        verbose_name = "Строка шага проверки"
        verbose_name_plural = "Строки шагов проверки"


class ReportCheckRule(models.Model):
    """Запуск проверки отчёта: продукт, экспертиза, разделы и условие завершения."""

    class CheckType(models.TextChoices):
        SKILL = "skill", "Навык"
        MACRO = "macro", "Макрос"

    class CompletionMode(models.TextChoices):
        SUM = "sum", "Сумма замечаний"
        PER_ITEM = "per_item", "Контроль порога макросов и навыков"
        SUM_AND_PER_ITEM = "sum_and_per_item", "Сумма замечаний с контролем порогов"

    position = models.PositiveIntegerField(default=0, db_index=True, verbose_name="Позиция")
    product = models.ForeignKey(
        Product,
        on_delete=models.SET_NULL,
        related_name="report_check_rules",
        verbose_name="Продукт",
        null=True,
        blank=True,
    )
    expertise_dir = models.ForeignKey(
        "policy_app.ExpertiseDirection",
        on_delete=models.SET_NULL,
        related_name="report_check_rules",
        verbose_name="Экспертиза",
        null=True,
        blank=True,
    )
    section = models.ForeignKey(
        TypicalSection,
        on_delete=models.SET_NULL,
        related_name="report_check_rules",
        verbose_name="Раздел",
        null=True,
        blank=True,
    )
    is_full_report = models.BooleanField("Весь отчет", default=False, db_index=True)
    completion_mode = models.CharField(
        "Условия завершения",
        max_length=32,
        choices=CompletionMode.choices,
        default=CompletionMode.SUM,
        db_index=True,
    )
    finding_threshold = models.PositiveIntegerField("Пороговое значение", default=0)
    clear_comments = models.BooleanField("Очистка", default=False)
    review_order = models.JSONField("Порядок", default=default_report_review_order, blank=True)

    class Meta:
        ordering = ["position", "id"]
        verbose_name = "Запуск проверки отчёта"
        verbose_name_plural = "Запуски проверки отчётов"

    def __str__(self):
        return f"{self.get_completion_mode_display()}: {self.product_label}"

    @property
    def product_label(self) -> str:
        if self.product_id:
            return getattr(self.product, "short_name", "") or str(self.product)
        return "Все продукты"

    @property
    def expertise_label(self) -> str:
        if self.expertise_dir_id:
            return getattr(self.expertise_dir, "short_name", "") or str(self.expertise_dir)
        return "Все направления"

    @property
    def section_label(self) -> str:
        if self.is_full_report:
            from .report_submission import FULL_REPORT_LABEL
            return FULL_REPORT_LABEL
        if not self.section_id:
            from .report_check import ALL_DIRECTION_SECTIONS_LABEL, ALL_SECTIONS_LABEL
            return ALL_DIRECTION_SECTIONS_LABEL if self.expertise_dir_id else ALL_SECTIONS_LABEL
        from .report_submission import typical_section_short
        return typical_section_short(self.section) or str(self.section)

    @property
    def threshold_label(self) -> str:
        if self.completion_mode == self.CompletionMode.PER_ITEM:
            return ""
        return str(int(self.finding_threshold or 0))

    @property
    def composition_label(self) -> str:
        from .report_submission import format_check_composition_label

        return format_check_composition_label(self.lines.all())

    @property
    def clear_comments_label(self) -> str:
        return "Да" if self.clear_comments else "Нет"

    @property
    def review_order_label(self) -> str:
        from .report_review import format_review_order

        return format_review_order(self.review_order)


class ReportCheckLine(models.Model):
    """Одна проверка внутри запуска: макрос или навык и её порог."""

    rule = models.ForeignKey(
        ReportCheckRule,
        on_delete=models.CASCADE,
        related_name="lines",
        verbose_name="Запуск",
    )
    position = models.PositiveIntegerField(default=0, db_index=True, verbose_name="Позиция")
    check_type = models.CharField(
        "Тип проверки",
        max_length=16,
        choices=ReportCheckRule.CheckType.choices,
        default=ReportCheckRule.CheckType.MACRO,
        db_index=True,
    )
    macro = models.ForeignKey(
        ReportMacro,
        on_delete=models.CASCADE,
        related_name="check_lines",
        verbose_name="Название",
    )
    finding_threshold = models.PositiveIntegerField("Пороговое значение", default=0)
    is_enabled = models.BooleanField("Участвует в запуске", default=True)

    class Meta:
        ordering = ["position", "id"]
        verbose_name = "Строка запуска проверки"
        verbose_name_plural = "Строки запуска проверки"

    def __str__(self):
        return self.macro.display_label if self.macro_id else ""


def report_line_participates(line) -> bool:
    """Строка входит в запуск, пока напротив неё стоит галочка."""
    return bool(getattr(line, "is_enabled", True))


class ReportCheckRun(models.Model):
    """Durable execution state for a resumable report check."""

    class Status(models.TextChoices):
        QUEUED = "queued", "В очереди"
        EXTRACTING = "extracting", "Чтение документа"
        RUNNING = "running", "Проверка"
        VALIDATING = "validating", "Проверка результатов"
        RENDERING = "rendering", "Вставка примечаний"
        DONE = "done", "Завершено"
        PARTIAL = "partial", "Частично"
        ERROR = "error", "Ошибка"
        CANCELLED = "cancelled", "Отменено"

    upload = models.ForeignKey(
        PerformerReportUpload,
        on_delete=models.CASCADE,
        related_name="check_runs",
    )
    source_sha256 = models.CharField(max_length=64, db_index=True)
    config_sha256 = models.CharField(max_length=64, blank=True, default="")
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.QUEUED,
        db_index=True,
    )
    strategy = models.CharField(max_length=64, blank=True, default="")
    clear_comments = models.BooleanField(default=False)
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["upload", "source_sha256", "status"],
                name="projects_ap_upload__98f13e_idx",
            ),
        ]


class ReportCheckChunk(models.Model):
    """One idempotent model request within a report check run."""

    class Status(models.TextChoices):
        PENDING = "pending", "Ожидает"
        RUNNING = "running", "Выполняется"
        RETRY = "retry", "Повтор"
        DONE = "done", "Готово"
        ERROR = "error", "Ошибка"
        CANCELLED = "cancelled", "Отменено"

    run = models.ForeignKey(
        ReportCheckRun,
        on_delete=models.CASCADE,
        related_name="chunks",
    )
    line = models.ForeignKey(
        ReportCheckLine,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="check_chunks",
    )
    skill_name = models.CharField(max_length=255)
    skill_version = models.CharField(max_length=64, blank=True, default="")
    model_id = models.CharField(max_length=255, blank=True, default="")
    chunk_id = models.CharField(max_length=96)
    ordinal = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    payload_sha256 = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    response = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    retry_at = models.DateTimeField(null=True, blank=True)
    error = models.TextField(blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["ordinal", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["run", "line", "chunk_id"],
                name="uniq_report_check_chunk",
            ),
        ]
        indexes = [
            models.Index(
                fields=["status", "retry_at"],
                name="projects_ap_status_2b34b5_idx",
            ),
        ]


class ReportCheckFinding(models.Model):
    """Validated or rejected finding returned by a chunk."""

    class Status(models.TextChoices):
        ACCEPTED = "accepted", "Принято"
        REJECTED = "rejected", "Отклонено"
        SUPPRESSED = "suppressed", "Подавлено"
        PLACED = "placed", "Вставлено"

    chunk = models.ForeignKey(
        ReportCheckChunk,
        on_delete=models.CASCADE,
        related_name="findings",
    )
    fingerprint = models.CharField(max_length=64, db_index=True)
    status = models.CharField(max_length=16, choices=Status.choices)
    rule_id = models.CharField(max_length=128, blank=True, default="")
    anchor_id = models.CharField(max_length=255, blank=True, default="")
    start = models.PositiveIntegerField(default=0)
    end = models.PositiveIntegerField(default=0)
    quote = models.TextField(blank=True, default="")
    message = models.TextField(blank=True, default="")
    replacement = models.TextField(blank=True, default="")
    reason = models.TextField(blank=True, default="")
    raw = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["start", "end", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["chunk", "fingerprint"],
                name="uniq_report_check_finding",
            ),
        ]


class ReportModelThrottle(models.Model):
    """Cross-process single-slot throttle and cooldown per model route."""

    route_key = models.CharField(max_length=320, unique=True)
    active_token = models.CharField(max_length=64, blank=True, default="")
    active_until = models.DateTimeField(null=True, blank=True)
    cooldown_until = models.DateTimeField(null=True, blank=True)
    last_started_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class SourceDataTargetFolder(models.Model):
    """Хранит выбранную пользователем целевую папку уровня 1
    для создания пространства исходных данных."""
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="source_data_target_folder",
    )
    folder_name = models.CharField(max_length=255)

    class Meta:
        verbose_name = "Целевая папка исходных данных"
        verbose_name_plural = "Целевые папки исходных данных"

    def __str__(self):
        return f"{self.user}: {self.folder_name}"


class ContractProjectTargetFolder(models.Model):
    """Хранит выбранную пользователем целевую папку уровня 1
    для создания проекта договора."""
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="contract_project_target_folder",
    )
    folder_name = models.CharField(max_length=255)

    class Meta:
        verbose_name = "Целевая папка проекта договора"
        verbose_name_plural = "Целевые папки проекта договора"

    def __str__(self):
        return f"{self.user}: {self.folder_name}"


from projects_app.office_dsh_models import OfficeDshChat, OfficeDshTurn  # noqa: E402,F401
from projects_app.office_ai_models import OfficeAiChat, OfficeAiTurn  # noqa: E402,F401