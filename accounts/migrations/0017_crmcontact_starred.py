from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0016_crm_outreach_email_opened"),
    ]

    operations = [
        migrations.AddField(
            model_name="crmcontact",
            name="starred",
            field=models.BooleanField(db_index=True, default=False),
        ),
    ]
