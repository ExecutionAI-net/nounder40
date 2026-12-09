"""Freeze what the lessons already held are paid at, the moment before a
change that would move it (catalog/lesson_terms.py has the whole story).

Every way a lesson's room cost or fee can change without the lesson being
touched goes through one of these four models: the room, the compensation
plan, a plan's per-type rate, the teacher's link to the school (which names
her plan). Freezing more often than needed is harmless -- the values frozen
are the current ones -- so a save is not inspected for what it changes.
"""

from django.db.models.signals import pre_delete, pre_save

from .lesson_terms import before_lesson_save, freeze_held_lessons


def _room_school(room):
    return room.location.school_id if room.location_id else None


def _rate_school(rate):
    return rate.plan.school_id if rate.plan_id else None


def _own_school(obj):
    return obj.school_id


# model label -> (its school, whether a NEW row can move a lesson's figures)
_SOURCES = {
    "schools.SchoolRoom": (_room_school, False),
    "teachers.CompensationPlan": (_own_school, False),
    # a rate added to a plan changes the fee of that lesson type at once
    "teachers.CompensationPlanRate": (_rate_school, True),
    "teachers.TeacherSchool": (_own_school, False),
}


def _freeze_before_save(sender, instance, raw=False, **kwargs):
    school_of, on_create = _SOURCES[sender._meta.label]
    if raw or (instance._state.adding and not on_create):
        return
    school_id = school_of(instance)
    if school_id:
        freeze_held_lessons(school_id)


def _freeze_before_delete(sender, instance, **kwargs):
    school_id = _SOURCES[sender._meta.label][0](instance)
    if school_id:
        freeze_held_lessons(school_id)


for _label in _SOURCES:
    pre_save.connect(_freeze_before_save, sender=_label, dispatch_uid=f"catalog.terms.save.{_label}")
    pre_delete.connect(_freeze_before_delete, sender=_label, dispatch_uid=f"catalog.terms.delete.{_label}")
pre_save.connect(before_lesson_save, sender="catalog.Lesson", dispatch_uid="catalog.terms.lesson.pre_save")
