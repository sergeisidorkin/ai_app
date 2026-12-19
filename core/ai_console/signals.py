from django.contrib.auth import get_user_model
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from core.ai_console.service import AiConsoleError, restore_console_access, revoke_console_access
from core.models import PersonalAiConsole

User = get_user_model()


@receiver(pre_save, sender=User)
def _remember_user_active(sender, instance, **kwargs):
    if not instance.pk:
        instance._ai_console_was_active = True
        return
    previous = sender.objects.filter(pk=instance.pk).values_list("is_active", flat=True).first()
    instance._ai_console_was_active = True if previous is None else bool(previous)


@receiver(post_save, sender=User)
def _revoke_console_when_user_deactivated(sender, instance, **kwargs):
    was_active = getattr(instance, "_ai_console_was_active", True)
    if was_active and not instance.is_active:
        revoke_console_access(instance)


@receiver(pre_save, sender=PersonalAiConsole)
def _remember_console_enabled(sender, instance, **kwargs):
    if not instance.pk:
        instance._ai_console_was_enabled = bool(instance.enabled)
        return
    previous = sender.objects.filter(pk=instance.pk).values_list("enabled", flat=True).first()
    instance._ai_console_was_enabled = True if previous is None else bool(previous)


@receiver(post_save, sender=PersonalAiConsole)
def _revoke_console_when_disabled(sender, instance, **kwargs):
    was_enabled = getattr(instance, "_ai_console_was_enabled", True)
    if was_enabled and not instance.enabled:
        revoke_console_access(instance.user)
        return
    if (not was_enabled) and instance.enabled:
        try:
            restore_console_access(instance)
        except AiConsoleError:
            pass
