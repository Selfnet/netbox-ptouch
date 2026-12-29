from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('netbox_ptouch', '0003_visual_editor')]

    operations = [
        migrations.AddField(
            model_name='labeldesign',
            name='elements',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
