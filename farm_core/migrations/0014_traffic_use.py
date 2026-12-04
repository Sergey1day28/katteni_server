import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('farm_core', '0013_account_ea_id_bigint'),
    ]

    operations = [
        migrations.CreateModel(
            name='TrafficUse',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('client_event_id', models.CharField(max_length=64, unique=True)),
                ('date', models.DateField()),
                ('at', models.DateTimeField()),
                ('action', models.CharField(max_length=200)),
                ('bytes', models.BigIntegerField()),
                ('ip', models.GenericIPAddressField(blank=True, null=True)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='traffic_uses', to='farm_core.account')),
            ],
        ),
    ]
