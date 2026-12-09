from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0024_lesson_no_teacher'),
    ]

    operations = [
        migrations.AddField(
            model_name='lesson',
            name='terms_frozen_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name='lesson',
            name='terms_snapshot',
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
    ]
