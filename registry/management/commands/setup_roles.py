from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

MODELS = ["campus", "office", "recordseries", "box", "folder", "movement", "disposalbatch"]


def perms(*codenames):
    return list(Permission.objects.filter(content_type__app_label="registry", codename__in=codenames))


class Command(BaseCommand):
    help = "Create or refresh the Records Officer, Records Custodian and Viewer groups."

    def handle(self, *args, **opts):
        view_all = [f"view_{m}" for m in MODELS]
        roles = {
            # Full control, including approving retention and finalizing disposal.
            "Records Officer": [f"{a}_{m}" for m in MODELS for a in ("add", "change", "delete", "view")]
            + ["approve_series", "view_confidential"],
            # Day-to-day: register boxes and folders, log movements. Cannot approve retention or dispose.
            "Records Custodian": view_all
            + ["add_box", "change_box", "add_folder", "change_folder", "delete_folder", "add_movement", "add_recordseries", "change_recordseries", "view_confidential"],
            # Read-only, and never sees confidential boxes.
            "Viewer": ["view_box", "view_folder", "view_recordseries", "view_movement", "view_office", "view_campus"],
        }
        for name, codenames in roles.items():
            group, _ = Group.objects.get_or_create(name=name)
            found = perms(*codenames)
            missing = set(codenames) - {p.codename for p in found}
            if missing:
                raise SystemExit(f"Missing permissions {missing}. Run migrate first.")
            group.permissions.set(found)
            self.stdout.write(self.style.SUCCESS(f"{name}: {len(found)} permissions"))
        self.stdout.write("Give users staff status so they can use the admin screens, then add them to one group.")
