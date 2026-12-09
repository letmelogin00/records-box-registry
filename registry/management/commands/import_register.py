"""Import the Phase 1 spreadsheet (Records_Register_Campus06.xlsx) into the database.

Reads the sheets by header name, skips rows whose remarks say "Example row",
and runs everything in one transaction: any error rolls the whole import back.
Re-running is safe: existing campuses, offices, series and boxes are updated
in place, folders are matched on box + number, and movements already imported
are not duplicated.
"""
import re
from datetime import date, datetime, time

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from openpyxl import load_workbook

from registry.models import Box, Campus, Folder, Movement, Office, RecordSeries

SOURCE = {"GRDS": "GRDS", "Agency RDS": "AGENCY_RDS", "ISO procedure": "ISO", "None yet": "NONE", "": "NONE"}
DISPOSITION = {"Dispose": "DISPOSE", "Permanent": "PERMANENT", "Transfer to NAP": "TRANSFER", "": "DISPOSE"}
CONTAINER = {"Storage box": "BOX", "Lever arch binder": "BINDER", "Magazine file": "MAGAZINE", "": "BOX"}
ACCESS = {"Public": "PUBLIC", "Restricted": "RESTRICTED", "Confidential": "CONFIDENTIAL", "": "RESTRICTED"}
BOX_STATUS = {"In storage": "IN_STORAGE", "Checked out": "CHECKED_OUT", "Disposed": "DISPOSED", "Transferred to NAP": "TRANSFERRED", "": "IN_STORAGE"}
ACTION = {"Labelled": "LABELLED", "Retrieved": "RETRIEVED", "Returned": "RETURNED", "Relocated": "RELOCATED", "Disposed": "DISPOSED", "Transferred to NAP": "TRANSFERRED"}


def text(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def as_date(v):
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return datetime.strptime(text(v), "%Y-%m-%d").date()


def as_int(v):
    t = text(v)
    return int(float(t)) if t else None


def rows(ws):
    it = ws.iter_rows(values_only=True)
    header = [text(h) for h in next(it)]
    for n, values in enumerate(it, start=2):
        row = dict(zip(header, values))
        if not any(text(v) for v in values):
            continue
        yield n, row


def is_example(row):
    return any("example row" in text(v).lower() for v in row.values())


class Command(BaseCommand):
    help = "Import the Phase 1 Excel register (Lists, Series, Boxes, Folders, Movements)."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--dry-run", action="store_true", help="Validate and report, then roll back.")

    def handle(self, path, dry_run=False, **opts):
        try:
            wb = load_workbook(path, data_only=True, read_only=True)
        except Exception as e:
            raise CommandError(f"Cannot open {path}: {e}")
        for sheet in ("Lists", "Series", "Boxes", "Folders", "Movements"):
            if sheet not in wb.sheetnames:
                raise CommandError(f"Sheet '{sheet}' not found. Is this the Phase 1 register?")
        self.warnings = []
        self.box_status = {}
        counts = {}
        try:
            with transaction.atomic():
                campus = self.import_lists(wb["Lists"], counts)
                self.import_series(wb["Series"], campus, counts)
                self.import_boxes(wb["Boxes"], campus, counts)
                self.import_folders(wb["Folders"], counts)
                self.import_movements(wb["Movements"], counts)
                if dry_run:
                    raise _DryRun()
        except _DryRun:
            self.stdout.write(self.style.WARNING("Dry run: nothing was saved."))
        for w in self.warnings:
            self.stdout.write(self.style.WARNING(w))
        for k, v in counts.items():
            self.stdout.write(f"{k}: {v}")
        if not dry_run:
            self.stdout.write(self.style.SUCCESS("Import complete."))

    def fail(self, sheet, n, msg):
        raise CommandError(f"{sheet} row {n}: {msg}")

    def import_lists(self, ws, counts):
        settings = {}
        for row in ws.iter_rows(min_row=2, max_col=2, values_only=True):
            if text(row[0]):
                settings[text(row[0])] = text(row[1])
        code = settings.get("Campus code")
        if not code:
            raise CommandError("Lists: 'Campus code' is empty.")
        code = code.zfill(2) if code.isdigit() else code
        campus, _ = Campus.objects.update_or_create(code=code, defaults={"name": settings.get("Campus name") or f"Campus {code}"})
        n = 0
        for row in ws.iter_rows(min_row=2, min_col=4, max_col=5, values_only=True):
            oc, name = text(row[0]).upper(), text(row[1])
            if oc:
                Office.objects.update_or_create(campus=campus, code=oc, defaults={"name": name or oc})
                n += 1
        counts["Offices"] = n
        return campus

    def import_series(self, ws, campus, counts):
        n = 0
        for i, r in rows(ws):
            code = text(r.get("Series ID"))
            if not code or is_example(r):
                continue
            office_code = text(r.get("Office code")).upper()
            office = Office.objects.filter(campus=campus, code=office_code).first() if office_code else None
            s, _ = RecordSeries.objects.get_or_create(code=code, defaults={"title": text(r.get("Records series title")) or code})
            s.title = text(r.get("Records series title")) or code
            s.description = text(r.get("Description"))
            s.office = office
            s.retention_source = SOURCE.get(text(r.get("Retention source")), "NONE")
            s.source_reference = text(r.get("Source reference (item no. / procedure no.)"))
            s.active_years = as_int(r.get("Active (yrs)"))
            s.storage_years = as_int(r.get("Storage (yrs)"))
            s.final_disposition = DISPOSITION.get(text(r.get("Final disposition")), "DISPOSE")
            s.remarks = text(r.get("Remarks"))
            wanted = "APPROVED" if text(r.get("Retention status")) == "Approved" else "PROVISIONAL"
            s.retention_status = wanted
            if wanted == "APPROVED":
                problems = s.approval_problems()
                if problems:
                    s.retention_status = "PROVISIONAL"
                    self.warnings.append(f"Series {code}: imported as Provisional, not Approved. " + " ".join(problems))
                else:
                    self.warnings.append(f"Series {code}: imported as Approved. A Records Officer should confirm it in the app.")
            s.save()
            n += 1
        counts["Series"] = n

    def import_boxes(self, ws, campus, counts):
        n = 0
        for i, r in rows(ws):
            if is_example(r) or not text(r.get("Office code")):
                continue
            office = Office.objects.filter(campus=campus, code=text(r.get("Office code")).upper()).first()
            if not office:
                self.fail("Boxes", i, f"office code {r.get('Office code')} is not on the Lists sheet.")
            series = RecordSeries.objects.filter(code=text(r.get("Series ID"))).first()
            if not series:
                self.fail("Boxes", i, f"series {r.get('Series ID')!r} not found on the Series sheet.")
            year, seq = as_int(r.get("Year boxed")), as_int(r.get("Seq no."))
            if not year or not seq:
                self.fail("Boxes", i, "year boxed and seq no. are required.")
            box = Box.objects.filter(campus=campus, office=office, year=year, seq=seq).first() or Box(campus=campus, office=office, year=year, seq=seq)
            box.container = CONTAINER.get(text(r.get("Container type")), "BOX")
            box.series = series
            box.date_from = as_date(r.get("Date from"))
            box.date_to = as_date(r.get("Date to"))
            if not box.date_from or not box.date_to:
                self.fail("Boxes", i, "Date from and Date to are required.")
            box.access = ACCESS.get(text(r.get("Access")), "RESTRICTED")
            # Optional columns (added for the CRMU label); left alone when the sheet doesn't have them.
            if "Title on label" in r:
                box.title = text(r.get("Title on label"))[:300]
            if "Records medium" in r:
                medium = text(r.get("Records medium")).lower()
                box.records_medium = next((v for v, lbl in Box.Medium.choices if medium and lbl.lower().startswith(medium)), Box.Medium.PAPER)
            loc = [re.sub(r"^(bldg\.?|building|rm\.?|room|rack|shelf)\s+", "", p.strip(), flags=re.I) for p in text(r.get("Location (Bldg / Rm / Rack / Shelf)")).split("/")]
            loc += [""] * (4 - len(loc))
            box.building, box.room, box.rack, box.shelf = [p[:40] for p in loc[:3]] + [" / ".join(loc[3:]).strip(" /")[:40]]
            vol = r.get("Volume (cu. m)")
            box.volume_cu_m = round(float(vol), 3) if text(vol) else None
            box.status = BOX_STATUS.get(text(r.get("Box status")), "IN_STORAGE")
            box.labelled_on = as_date(r.get("Date labelled"))
            remarks = text(r.get("Remarks"))
            custodian = text(r.get("Custodian"))
            box.remarks = (remarks + (f"\nCustodian (from spreadsheet): {custodian}" if custodian else "")).strip()
            try:
                box.full_clean(exclude=["box_id"])
            except ValidationError as e:
                self.fail("Boxes", i, "; ".join(e.messages))
            box.save()
            self.box_status[box.pk] = box.status
            expected = text(r.get("Box ID"))
            if expected and expected != box.box_id:
                self.warnings.append(f"Boxes row {i}: spreadsheet ID {expected} became {box.box_id}.")
            n += 1
        counts["Boxes"] = n

    def import_folders(self, ws, counts):
        n = 0
        for i, r in rows(ws):
            if is_example(r) or not text(r.get("Box ID")):
                continue
            box = Box.objects.filter(box_id=text(r.get("Box ID"))).first()
            if not box:
                self.fail("Folders", i, f"box {r.get('Box ID')} not found.")
            number = as_int(r.get("Folder no."))
            if not number:
                self.fail("Folders", i, "folder no. is required.")
            Folder.objects.update_or_create(box=box, number=number, defaults={
                "description": text(r.get("Folder / document description"))[:400] or "(no description)",
                "date_from": as_date(r.get("Date from")),
                "date_to": as_date(r.get("Date to")),
                "pages": as_int(r.get("Pages")),
                "contains_personal_data": text(r.get("Contains personal data?")).upper() == "Y",
                "remarks": text(r.get("Remarks"))[:300],
            })
            n += 1
        counts["Folders"] = n

    def import_movements(self, ws, counts):
        n = 0
        for i, r in rows(ws):
            if is_example(r) or not text(r.get("Box ID")):
                continue
            box = Box.objects.filter(box_id=text(r.get("Box ID"))).first()
            if not box:
                self.fail("Movements", i, f"box {r.get('Box ID')} not found.")
            action = ACTION.get(text(r.get("Action")))
            if not action:
                self.fail("Movements", i, f"unknown action {r.get('Action')!r}.")
            d = as_date(r.get("Date")) or timezone.localdate()
            when = timezone.make_aware(datetime.combine(d, time(12, 0)))
            logged = text(r.get("Logged by (custodian)"))
            purpose = text(r.get("Purpose / reference"))
            if logged:
                purpose = f"{purpose} [logged by {logged}, imported]".strip()
            _, created = Movement.objects.get_or_create(
                box=box, action=action, logged_at=when, person=text(r.get("Person"))[:200],
                defaults={"person_office": text(r.get("Office"))[:200], "purpose": purpose[:300], "expected_return": as_date(r.get("Expected return"))},
            )
            n += int(created)
        # The Boxes sheet's status column is authoritative; movement history must not overwrite it.
        for pk, status in self.box_status.items():
            Box.objects.filter(pk=pk).update(status=status)
        counts["Movements (new)"] = n


class _DryRun(Exception):
    pass
