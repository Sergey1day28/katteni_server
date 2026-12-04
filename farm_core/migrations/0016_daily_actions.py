import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('farm_core', '0015_account_proxy'),
    ]

    operations = [
        migrations.CreateModel(
            name='AccountDailySummary',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField()),
                ('total_traffic_bytes', models.BigIntegerField(default=0)),
                ('traffic_login', models.BigIntegerField(default=0)),
                ('traffic_club', models.BigIntegerField(default=0)),
                ('traffic_preview', models.BigIntegerField(default=0)),
                ('traffic_sbc', models.BigIntegerField(default=0)),
                ('traffic_packs', models.BigIntegerField(default=0)),
                ('traffic_snipe', models.BigIntegerField(default=0)),
                ('traffic_items', models.BigIntegerField(default=0)),
                ('traffic_misc', models.BigIntegerField(default=0)),
                ('sessions_count', models.IntegerField(default=0)),
                ('last_ip', models.GenericIPAddressField(blank=True, null=True)),
                ('balance_start', models.IntegerField(blank=True, null=True)),
                ('balance_end', models.IntegerField(blank=True, null=True)),
                ('market_searches', models.IntegerField(default=0)),
                ('card_count', models.IntegerField(default=0)),
                ('club_cards', models.IntegerField(default=0)),
                ('sbc_collected', models.IntegerField(default=0)),
                ('sbc_failed', models.IntegerField(default=0)),
                ('packs_opened', models.IntegerField(default=0)),
                ('preview_opened', models.IntegerField(default=0)),
                ('preview_bought', models.IntegerField(default=0)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='daily_summaries', to='farm_core.account')),
            ],
        ),
        migrations.CreateModel(
            name='DailyAction',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('client_event_id', models.CharField(max_length=64, unique=True)),
                ('date', models.DateField()),
                ('at', models.DateTimeField()),
                ('kind', models.CharField(max_length=32)),
                ('status', models.CharField(blank=True, max_length=64)),
                ('traffic_bytes', models.BigIntegerField(default=0)),
                ('market_searches', models.IntegerField(default=0)),
                ('card_count', models.IntegerField(default=0)),
                ('payload', models.JSONField(default=dict)),
                ('account', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='daily_actions', to='farm_core.account')),
            ],
        ),
        migrations.AddConstraint(
            model_name='accountdailysummary',
            constraint=models.UniqueConstraint(fields=('account', 'date'), name='account_daily_summary_unique'),
        ),
        migrations.AddIndex(
            model_name='dailyaction',
            index=models.Index(fields=['account', 'date'], name='daily_action_account_date'),
        ),
    ]
