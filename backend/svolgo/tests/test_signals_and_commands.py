"""When writes are queued, and the commands' guard on the target office."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

pytestmark = pytest.mark.django_db

ON = dict(SVOLGO_SYNC_ENABLED=True, SVOLGO_BASE_URL="https://danzaclassica.dev.svolgo.ai",
          SVOLGO_API_KEY="k", SVOLGO_API_SECRET="s")


def test_nothing_is_queued_while_the_mirror_is_off(graph, django_capture_on_commit_callbacks):
    with patch("svolgo.tasks.push_record_task.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            graph["lesson"].save()
    delay.assert_not_called()


@override_settings(**ON)
def test_a_save_is_queued_after_commit(graph, django_capture_on_commit_callbacks):
    with patch("svolgo.tasks.push_record_task.delay") as delay:
        with django_capture_on_commit_callbacks(execute=False) as callbacks:
            graph["lesson"].save()
        delay.assert_not_called()  # not before the commit
        for callback in callbacks:
            callback()
    delay.assert_any_call("lesson", str(graph["lesson"].pk))


@override_settings(**ON)
def test_attendance_is_queued_on_its_booking(graph, django_capture_on_commit_callbacks):
    with patch("svolgo.tasks.push_record_task.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            graph["attendance"].save()
    delay.assert_any_call("booking", str(graph["booking"].pk))


@override_settings(**ON)
def test_a_delete_is_queued_as_a_removal(graph, django_capture_on_commit_callbacks):
    with patch("svolgo.tasks.remove_record_task.delay") as delay:
        with django_capture_on_commit_callbacks(execute=True):
            pk = str(graph["document"].pk)
            graph["document"].delete()
    delay.assert_any_call("student_document", pk)


@override_settings(**ON)
def test_rows_left_without_their_school_are_sent_again(graph, django_capture_on_commit_callbacks):
    # Student.school is SET_NULL: Django blanks it with an UPDATE, no signal.
    with patch("svolgo.tasks.push_record_task.delay") as push, patch("svolgo.tasks.remove_record_task.delay"):
        with django_capture_on_commit_callbacks(execute=True):
            graph["school"].delete()
    push.assert_any_call("student", str(graph["student"].pk))


@override_settings(**{**ON, "SVOLGO_BASE_URL": "https://danzaclassica.svolgo.ai"})
def test_commands_refuse_a_production_office():
    with pytest.raises(CommandError, match="not a development office"):
        call_command("svolgo_setup_schema", stdout=StringIO())


@override_settings(SVOLGO_BASE_URL="", SVOLGO_API_KEY="", SVOLGO_API_SECRET="")
def test_backfill_counts_without_credentials(graph):
    out = StringIO()
    call_command("svolgo_backfill", stdout=out)
    text = out.getvalue()
    assert "counting from the local ledger only" in text
    assert "nothing was sent" in text


@override_settings(**ON)
def test_setup_schema_plans_by_default(office):
    with patch("svolgo.management.commands.svolgo_setup_schema.get_client", return_value=office):
        out = StringIO()
        call_command("svolgo_setup_schema", stdout=out)
    assert "Plan only" in out.getvalue()
    assert office.writes() == []
