from django.core.management.base import BaseCommand

from accounts.entitlements import expire_apple_access


class Command(BaseCommand):
    help = "Disable recording for expired Apple subscriptions."

    def handle(self, *args, **options):
        count = expire_apple_access()
        if count:
            self.stdout.write(f"Expired {count} Apple accounts")
