from django.apps import AppConfig


class SvolgoConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "svolgo"
    verbose_name = "Svolgo CRM sync"

    def ready(self):
        from . import signals

        signals.connect()
