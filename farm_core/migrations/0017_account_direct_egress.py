from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('farm_core', '0016_daily_actions'),
    ]

    operations = [
        migrations.AddField(
            model_name='account',
            name='direct_egress',
            field=models.BooleanField(default=False),
        ),
    ]
