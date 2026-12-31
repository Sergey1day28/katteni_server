import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('farm_core', '0017_account_direct_egress'),
    ]

    operations = [
        migrations.AddField(
            model_name='sbcset',
            name='own_folder',
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='own_sbc_set',
                to='farm_core.folder',
            ),
        ),
    ]
