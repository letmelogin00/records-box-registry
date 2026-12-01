"""Copy the SQLite database to a timestamped file (offline / personal use).

Safe to run while the app is open: it uses SQLite's own backup function,
so the copy is consistent. Keeps the newest --keep copies in the folder.
For PostgreSQL use pg_dump instead.
"""
import sqlite3
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = "Back up the SQLite database to a timestamped file."

    def add_arguments(self, parser):
        parser.add_argument("--to", default=str(settings.BASE_DIR / "backups"), help="Folder for backups (e.g. a USB drive or synced folder).")
        parser.add_argument("--keep", type=int, default=30, help="How many backups to keep in that folder (0 = keep all).")

    def handle(self, *args, to, keep, **opts):
        if connection.vendor != "sqlite":
            raise CommandError("backup_db is for the offline SQLite database. On PostgreSQL use pg_dump.")
        folder = Path(to)
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"records-{datetime.now():%Y%m%d-%H%M%S}.sqlite3"
        connection.ensure_connection()
        dest = sqlite3.connect(target)
        try:
            connection.connection.backup(dest)
        finally:
            dest.close()
        removed = 0
        if keep > 0:
            old = sorted(folder.glob("records-*.sqlite3"))[:-keep]
            for f in old:
                f.unlink()
                removed += 1
        self.stdout.write(self.style.SUCCESS(f"Backup saved: {target}") + (f" ({removed} old backup(s) removed)" if removed else ""))
