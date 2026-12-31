from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('farm_core', '0018_sbc_set_own_folder'),
    ]

    operations = [
        migrations.AddField(
            model_name='sbcassignment',
            name='finished_items',
            field=models.JSONField(default=list),
        ),
        migrations.AddIndex(
            model_name='sbcattempt',
            index=models.Index(fields=['account', 'occurred_at'], name='sbc_attempt_account_time'),
        ),
    ]
