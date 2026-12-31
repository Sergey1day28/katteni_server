from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('farm_core', '0019_sbc_progress'),
    ]

    operations = [
        migrations.AddField(
            model_name='botsession',
            name='credentials_window_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
