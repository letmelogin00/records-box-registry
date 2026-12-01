from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "On first run, ask for an administrator account if none exists yet."

    def handle(self, *args, **opts):
        if get_user_model().objects.filter(is_superuser=True).exists():
            return
        self.stdout.write("First run: create your sign-in (username and a password of at least 10 characters).")
        call_command("createsuperuser", interactive=True)
