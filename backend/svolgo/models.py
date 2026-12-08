from django.db import models
from django.utils import timezone


class SyncState(models.Model):
    """The sync's ledger: one row per record of ours the office has (or has
    refused).

    It is what makes the mirror cheap and honest:
    - `svolgo_name` is the office's name for the record. For our own modules it
      equals our pk; for Contacts and Organizations the office chose it, and
      this is the only place it is remembered.
    - `payload_hash` is the hash of what was last sent: a record whose payload
      is unchanged is not sent again, so the nightly reconcile costs the
      office nothing for the rows that did not move.
    - `last_error` answers the one question a sync is always asked later —
      "why is this record out of date?" — and the admin lists it.
    """

    spec_key = models.CharField(max_length=40)
    object_id = models.CharField(max_length=64)
    svolgo_doctype = models.CharField(max_length=120)
    svolgo_name = models.CharField(max_length=255, blank=True)
    payload_hash = models.CharField(max_length=64, blank=True)
    synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    error_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "svolgo_sync_state"
        constraints = [
            models.UniqueConstraint(fields=["spec_key", "object_id"], name="uniq_svolgo_sync_state"),
        ]
        indexes = [models.Index(fields=["spec_key", "svolgo_name"], name="svolgo_sync_name_idx")]

    def __str__(self):
        return f"{self.spec_key}:{self.object_id} → {self.svolgo_doctype}/{self.svolgo_name or '?'}"

    @property
    def is_synced(self) -> bool:
        return bool(self.svolgo_name) and self.synced_at is not None
