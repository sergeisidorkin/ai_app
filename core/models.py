from django.conf import settings
from django.db import models


class CloudStorageSettings(models.Model):
    class PrimaryStorage(models.TextChoices):
        YANDEX_DISK = "yandex_disk", "Яндекс Диск"
        NEXTCLOUD = "nextcloud", "Nextcloud"

    singleton_pk = 1

    primary_storage = models.CharField(
        "Основное облачное хранилище",
        max_length=32,
        choices=PrimaryStorage.choices,
        default=PrimaryStorage.YANDEX_DISK,
    )
    nextcloud_root_path = models.CharField(
        "Корневой каталог Nextcloud",
        max_length=1024,
        blank=True,
        default="",
    )
    updated_at = models.DateTimeField("Обновлено", auto_now=True)

    class Meta:
        verbose_name = "Основное облачное хранилище"
        verbose_name_plural = "Основное облачное хранилище"

    def save(self, *args, **kwargs):
        self.pk = self.singleton_pk
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        return

    @classmethod
    def get_solo(cls):
        obj, _created = cls.objects.get_or_create(pk=cls.singleton_pk)
        return obj

    def __str__(self):
        return self.get_primary_storage_display()


class PersonalAiConsole(models.Model):
    """One on-demand OpenCode console per staff user."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="personal_ai_console",
        verbose_name="Пользователь",
    )
    slot = models.PositiveSmallIntegerField("Слот порта", unique=True)
    enabled = models.BooleanField("Доступ включён", default=False)
    internet_enabled = models.BooleanField(
        "Выход моделей в интернет",
        default=False,
        help_text="По умолчанию модели персональной консоли не выходят в интернет.",
    )
    monthly_budget_usd = models.DecimalField(
        "Месячный бюджет, USD",
        max_digits=8,
        decimal_places=2,
        default=25,
    )
    opencode_password_encrypted = models.TextField("Пароль OpenCode", blank=True, default="")
    litellm_virtual_key_encrypted = models.TextField("Виртуальный ключ LiteLLM", blank=True, default="")
    litellm_key_alias = models.CharField("Алиас ключа LiteLLM", max_length=255, blank=True, default="")
    last_active = models.DateTimeField("Последняя активность", null=True, blank=True)
    handoff_nonce = models.CharField("Одноразовый вход", max_length=64, blank=True, default="")
    handoff_expires_at = models.DateTimeField("Срок одноразового входа", null=True, blank=True)
    mounted_projects_digest = models.CharField(
        "Отпечаток смонтированных проектов",
        max_length=64,
        blank=True,
        default="",
    )
    created_at = models.DateTimeField("Создано", auto_now_add=True)
    updated_at = models.DateTimeField("Обновлено", auto_now=True)

    class Meta:
        verbose_name = "Персональная консоль ИИ"
        verbose_name_plural = "Персональные консоли ИИ"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(slot__gte=0) & models.Q(slot__lte=99),
                name="personal_ai_console_slot_range",
            )
        ]

    def __str__(self):
        return f"PersonalAiConsole:{self.user_id}:slot-{self.slot}"

    @property
    def host_port(self) -> int:
        return 4100 + int(self.slot)


class ConsoleGatewayModel(models.Model):
    """One live console alias that a superuser can enable for personal consoles."""

    alias = models.CharField("Алиас консоли", max_length=255, unique=True)
    provider = models.CharField("Провайдер", max_length=32)
    upstream_id = models.CharField("Идентификатор провайдера", max_length=255)
    enabled = models.BooleanField("Включена для консолей", default=False)
    present = models.BooleanField("Есть у провайдера", default=True)
    input_cost_per_token = models.FloatField("Цена входа за токен", null=True, blank=True)
    output_cost_per_token = models.FloatField("Цена выхода за токен", null=True, blank=True)
    cache_read_input_token_cost = models.FloatField(
        "Цена чтения кэша за токен",
        null=True,
        blank=True,
    )
    last_seen_at = models.DateTimeField("Последний раз в каталоге", null=True, blank=True)
    updated_at = models.DateTimeField("Обновлено", auto_now=True)

    class Meta:
        verbose_name = "Модель консоли ИИ"
        verbose_name_plural = "Модели консоли ИИ"
        ordering = ("provider", "alias")

    def __str__(self):
        return self.alias
