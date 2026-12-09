import datetime
import shutil
import tempfile
from io import StringIO
from pathlib import Path

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from openpyxl import load_workbook

from .models import Box, Campus, DisposalBatch, Movement, Office, RecordSeries

PHASE1 = Path(__file__).parent / "test_data" / "Records_Register_Campus06.xlsx"


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_roles", stdout=StringIO())
        cls.campus = Campus.objects.create(code="06", name="Test campus")
        cls.office = Office.objects.create(campus=cls.campus, code="admin", name="Administrative Office")
        cls.series = RecordSeries.objects.create(code="S-001", title="Office memoranda", office=cls.office)

        def user(name, group):
            u = User.objects.create_user(name, password="x-test-pass-123", is_staff=True)
            u.groups.add(Group.objects.get(name=group))
            return u

        cls.officer = user("officer", "Records Officer")
        cls.custodian = user("custodian", "Records Custodian")
        cls.viewer = user("viewer", "Viewer")

    def box(self, **kw):
        data = dict(campus=self.campus, office=self.office, year=2026, series=self.series,
                    date_from=datetime.date(2019, 1, 1), date_to=datetime.date(2019, 12, 31))
        data.update(kw)
        return Box.objects.create(**data)

    def approve(self, series, active=2, storage=3, source="GRDS", ref="[item]"):
        series.retention_source = source
        series.source_reference = ref
        series.active_years, series.storage_years = active, storage
        series.retention_status = RecordSeries.Status.APPROVED
        series.full_clean()
        series.save()


class BoxIdTests(Base):
    def test_ids_are_sequential_per_office_and_year(self):
        a, b = self.box(), self.box()
        c = self.box(year=2027)
        self.assertEqual(self.office.code, "ADMIN")
        self.assertEqual([a.box_id, b.box_id, c.box_id], ["06-ADMIN-2026-0001", "06-ADMIN-2026-0002", "06-ADMIN-2027-0001"])

    def test_date_to_before_date_from_rejected(self):
        b = Box(campus=self.campus, office=self.office, year=2026, series=self.series,
                date_from=datetime.date(2020, 1, 1), date_to=datetime.date(2019, 1, 1))
        with self.assertRaises(ValidationError):
            b.full_clean(exclude=["box_id", "seq"])


class RetentionTests(Base):
    def test_provisional_never_disposable(self):
        b = self.box()
        self.assertEqual(b.disposal_text, "PROVISIONAL – DO NOT DISPOSE")
        self.assertIsNone(b.eligible_year)
        self.assertFalse(b.is_eligible_now(datetime.date(2099, 1, 1)))

    def test_iso_procedure_cannot_be_approved(self):
        s = RecordSeries(code="S-ISO", title="QMS", retention_source="ISO", source_reference="QP-01",
                         active_years=1, storage_years=1, retention_status="APPROVED")
        with self.assertRaises(ValidationError):
            s.full_clean()

    def test_approved_series_gives_eligible_year(self):
        self.approve(self.series)
        b = Box.objects.get(pk=self.box().pk)
        self.assertEqual(b.eligible_year, 2024)
        self.assertEqual(b.disposal_text, "Eligible for disposal after Dec 2024")
        self.assertTrue(b.is_eligible_now(datetime.date(2025, 1, 1)))
        self.assertFalse(b.is_eligible_now(datetime.date(2024, 6, 1)))

    def test_permanent(self):
        self.series.final_disposition = "PERMANENT"
        self.series.save()
        self.assertEqual(self.box().disposal_text, "PERMANENT – DO NOT DISPOSE")


class ScanAccessTests(Base):
    def test_public_box_open_to_anyone(self):
        b = self.box(access="PUBLIC")
        self.assertEqual(self.client.get(b.get_absolute_url()).status_code, 200)

    def test_restricted_box_needs_sign_in(self):
        b = self.box(access="RESTRICTED")
        r = self.client.get(b.get_absolute_url())
        self.assertEqual(r.status_code, 401)
        self.assertNotContains(r, "Office memoranda", status_code=401)
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(b.get_absolute_url()).status_code, 200)

    def test_confidential_hidden_from_viewer(self):
        b = self.box(access="CONFIDENTIAL")
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(b.get_absolute_url()).status_code, 403)
        self.client.force_login(self.custodian)
        self.assertEqual(self.client.get(b.get_absolute_url()).status_code, 200)

    def test_unknown_box_404(self):
        self.assertEqual(self.client.get("/b/NOPE/").status_code, 404)


class MovementTests(Base):
    def test_retrieve_and_return_update_status(self):
        b = self.box()
        self.client.force_login(self.custodian)
        url = reverse("registry:log_movement", args=[b.box_id])
        self.client.post(url, {"action": "RETRIEVED", "person": "J. Dela Cruz"})
        b.refresh_from_db()
        self.assertEqual(b.status, Box.Status.CHECKED_OUT)
        self.client.post(url, {"action": "RETRIEVED", "person": "Someone else"})
        self.assertEqual(b.movements.filter(action="RETRIEVED").count(), 1)
        self.client.post(url, {"action": "RETURNED"})
        b.refresh_from_db()
        self.assertEqual(b.status, Box.Status.IN_STORAGE)

    def test_viewer_cannot_log(self):
        b = self.box()
        self.client.force_login(self.viewer)
        r = self.client.post(reverse("registry:log_movement", args=[b.box_id]), {"action": "RETRIEVED", "person": "x"})
        self.assertEqual(r.status_code, 403)

    def test_retrieval_needs_person(self):
        with self.assertRaises(ValidationError):
            Movement(box=self.box(), action="RETRIEVED").full_clean()


class DisposalTests(Base):
    def test_finalize_requires_authority_and_eligibility(self):
        self.approve(self.series)
        eligible = self.box()
        not_yet = self.box(date_to=datetime.date(2099, 12, 31), date_from=datetime.date(2099, 1, 1))
        batch = DisposalBatch.objects.create(request_reference="RAD-2026-01")
        batch.boxes.add(eligible, not_yet)
        with self.assertRaises(ValidationError):
            batch.finalize(self.officer)
        batch.boxes.remove(not_yet)
        batch.nap_authority_no, batch.nap_authority_date = "NAP-123", datetime.date(2026, 11, 1)
        batch.method, batch.disposed_on, batch.witnessed_by = "SHREDDING", datetime.date(2026, 11, 20), "A. Witness"
        batch.save()
        batch.finalize(self.officer)
        eligible.refresh_from_db()
        self.assertEqual(eligible.status, Box.Status.DISPOSED)
        self.assertTrue(eligible.movements.filter(action="DISPOSED").exists())

    def test_disposal_report_excludes_provisional(self):
        self.box()
        self.client.force_login(self.officer)
        r = self.client.get(reverse("registry:disposal"))
        self.assertContains(r, "No boxes are eligible")


class PagesTests(Base):
    def test_labels_render_qr(self):
        b = self.box()
        self.client.force_login(self.custodian)
        for kind in ("crmu", "box", "binder", "magazine"):
            r = self.client.get(reverse("registry:labels"), {"type": kind, "ids": str(b.pk)})
            self.assertContains(r, "<svg")
            self.assertContains(r, b.box_id)

    def test_dashboard_and_inventory(self):
        self.box()
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get("/").status_code, 200)
        r = self.client.get(reverse("registry:series_inventory"), {"format": "csv"})
        self.assertIn(b"S-001", r.content)

    def test_dashboard_requires_login(self):
        self.assertEqual(self.client.get("/").status_code, 302)


class ImportTests(TestCase):
    def test_import_phase1_template_skips_examples(self):
        out = StringIO()
        call_command("import_register", str(PHASE1), stdout=out)
        self.assertEqual(Campus.objects.get().code, "06")
        self.assertEqual(Office.objects.count(), 5)
        self.assertEqual(RecordSeries.objects.count(), 0)
        self.assertEqual(Box.objects.count(), 0)

    def test_import_filled_register(self):
        tmp = Path(tempfile.mkdtemp()) / "filled.xlsx"
        shutil.copy(PHASE1, tmp)
        wb = load_workbook(tmp)
        s = wb["Series"]
        for col, v in zip("ABDEFGHJK", ["S-010", "Travel orders", "HR", "GRDS", "[item 1]", 1, 4, "Dispose", "Approved"]):
            s[f"{col}4"] = v
        s["A5"], s["B5"], s["D5"], s["E5"], s["F5"], s["K5"] = "S-011", "QMS manuals", "QMS", "ISO procedure", "QP-01", "Approved"
        b = wb["Boxes"]
        for col, v in {"C": "HR", "D": 2026, "E": 7, "F": "Lever arch binder", "G": "S-010", "I": datetime.date(2018, 1, 1),
                       "J": datetime.date(2018, 12, 31), "P": "Confidential", "Q": "Bldg A / Rm 2 / Rack 3 / Shelf 4", "S": "In storage"}.items():
            b[f"{col}3"] = v
        f = wb["Folders"]
        f["A3"], f["B3"], f["C3"] = "06-HR-2026-0007", 1, "Travel orders Jan-Jun"
        m = wb["Movements"]
        m["A3"], m["B3"], m["C3"], m["D3"] = datetime.date(2026, 11, 2), "06-HR-2026-0007", "Retrieved", "Audit team"
        wb.save(tmp)

        out = StringIO()
        call_command("import_register", str(tmp), stdout=out)
        box = Box.objects.get(box_id="06-HR-2026-0007")
        self.assertEqual(box.container, "BINDER")
        self.assertEqual(box.access, "CONFIDENTIAL")
        self.assertEqual((box.building, box.room, box.rack, box.shelf), ("A", "2", "3", "4"))
        self.assertEqual(box.status, "IN_STORAGE")  # sheet status wins over movement history
        self.assertEqual(box.eligible_year, 2023)
        self.assertEqual(box.folders.count(), 1)
        self.assertEqual(box.movements.count(), 1)
        self.assertEqual(RecordSeries.objects.get(code="S-011").retention_status, "PROVISIONAL")
        self.assertIn("S-011: imported as Provisional", out.getvalue())
        call_command("import_register", str(tmp), stdout=StringIO())  # re-run is idempotent
        self.assertEqual(Box.objects.count(), 1)
        self.assertEqual(Movement.objects.count(), 1)

    def test_dry_run_saves_nothing(self):
        call_command("import_register", str(PHASE1), "--dry-run", stdout=StringIO())
        self.assertEqual(Campus.objects.count(), 0)


class OfflineModeTests(Base):
    def test_text_qr_carries_details_without_a_server(self):
        b = self.box()
        self.assertEqual(b.qr_payload.split("\n"), [
            f"BOX {b.box_id}", "Office memoranda", "Period: Jan 2019 - Dec 2019",
            "Retention: No RDS item yet, retention not set (Provisional)", "Disposal: PROVISIONAL - DO NOT DISPOSE"])
        self.assertTrue(b.qr_payload.isascii())
        self.assertNotIn("http", b.qr_payload)

    def test_confidential_text_qr_holds_only_the_id(self):
        b = self.box(access="CONFIDENTIAL")
        self.assertIn("CONFIDENTIAL - ask the Records Officer", b.qr_payload)
        self.assertNotIn("Office memoranda", b.qr_payload)

    def test_link_mode(self):
        from django.test import override_settings
        b = self.box()
        with override_settings(REGISTRY_QR_MODE="link", REGISTRY_BASE_URL="https://records.example"):
            self.assertEqual(b.qr_payload, f"https://records.example/b/{b.box_id}/")

    def test_search_accepts_scanned_text_or_link(self):
        from .views import extract_box_id
        b = self.box()
        self.client.force_login(self.custodian)
        for q in (b.box_id.lower(), b.qr_payload, f"http://x/b/{b.box_id}/"):
            self.assertEqual(extract_box_id(q), b.box_id)
            r = self.client.get("/", {"q": q})
            self.assertRedirects(r, b.get_absolute_url())


class BackupTests(TransactionTestCase):
    """Runs outside a wrapping transaction, like the real start-up backup."""

    def test_backup_db_copies_data_and_keeps_newest(self):
        campus = Campus.objects.create(code="06", name="Test")
        Office.objects.create(campus=campus, code="ADMIN", name="Admin")
        folder = Path(tempfile.mkdtemp())
        (folder / "records-20000101-000000.sqlite3").write_bytes(b"old")
        out = StringIO()
        call_command("backup_db", "--to", str(folder), "--keep", "1", stdout=out)
        files = list(folder.glob("records-*.sqlite3"))
        self.assertEqual(len(files), 1)
        self.assertIn("1 old backup(s) removed", out.getvalue())
        import sqlite3
        con = sqlite3.connect(files[0])
        try:
            self.assertEqual(con.execute("select count(*) from registry_office").fetchone()[0], 1)
        finally:
            con.close()


class CrmuLabelTests(Base):
    PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64

    def label(self, b, kind="crmu"):
        self.client.force_login(self.officer)
        return self.client.get(reverse("registry:labels"), {"type": kind, "ids": str(b.pk)})

    def test_label_shows_box_title_and_series_values(self):
        self.series.final_disposition = RecordSeries.Disposition.DISPOSE
        self.series.active_years, self.series.storage_years = 2, 3
        self.series.utility_administrative = self.series.utility_fiscal = True
        self.series.save()
        b = self.box(title="QCE of the NBC No. 461", records_medium=Box.Medium.PAPER,
                     volume_cu_m="0.050", checked_by="J. Cruz", date_checked=datetime.date(2026, 12, 1))
        r = self.label(b)
        for text in ("QCE of the NBC No. 461", b.box_id, "Temporary", "Adm / F", "2 yrs", "3 yrs",
                     "0.05 cu. m", "Paper", "Restricted", "J. Cruz", "Dec 1, 2026", "PROVISIONAL – DO NOT DISPOSE"):
            self.assertContains(r, text)
        self.assertIn("QCE of the NBC No. 461", b.qr_payload)

    def test_blank_title_falls_back_to_series(self):
        b = self.box()
        self.assertEqual(b.label_title, "Office memoranda")

    def test_permanent_series(self):
        self.series.final_disposition = RecordSeries.Disposition.PERMANENT
        self.series.save()
        b = self.box()
        self.assertEqual(self.series.time_value, "P")
        self.assertIn("permanent", b.retention_line)
        self.assertNotIn("not set", b.retention_line)
        self.assertContains(self.label(b), "<td>Permanent</td>", html=False)

    def test_long_title_still_gives_a_scannable_qr(self):
        from .qr import fits
        from .views import LABEL_TYPES, fitted_payload
        b = self.box(title="Disbursement vouchers with supporting documents " * 5, building="Main", room="101", rack="A", shelf="3")
        qr_mm = LABEL_TYPES["crmu"][3]
        self.assertFalse(fits(b.qr_payload, qr_mm))
        data = fitted_payload(b, qr_mm)
        self.assertTrue(fits(data, qr_mm))
        self.assertTrue(data.startswith(f"BOX {b.box_id}\nDisbursement"))
        self.assertNotIn("Main", b.qr_payload)  # location is never in the QR

    def test_seal_upload_and_label(self):
        from .admin import CampusForm
        from django.core.files.uploadedfile import SimpleUploadedFile
        form = CampusForm(instance=self.campus, data={"code": "06", "name": "SAN JOSE CAMPUS", "unit_name": "CRMU"},
                          files={"seal_upload": SimpleUploadedFile("seal.png", self.PNG)})
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        b = self.box()
        r = self.label(b)
        self.assertContains(r, reverse("registry:seal", args=["06"]))
        self.assertNotContains(r, "No seal uploaded")
        img = self.client.get(reverse("registry:seal", args=["06"]))
        self.assertEqual(img["Content-Type"], "image/png")
        self.assertEqual(img.content, self.PNG)

    def test_seal_rejects_non_images(self):
        from .admin import CampusForm
        from django.core.files.uploadedfile import SimpleUploadedFile
        form = CampusForm(instance=self.campus, data={"code": "06", "name": "X"},
                          files={"seal_upload": SimpleUploadedFile("seal.svg", b"<svg onload=alert(1)>")})
        self.assertFalse(form.is_valid())

    def test_missing_seal_warns(self):
        self.assertContains(self.label(self.box()), "No seal uploaded")


class PrintButtonTests(Base):
    def test_picker_lists_boxes_and_prints_ticked_ones(self):
        b1, b2 = self.box(title="QCE of the NBC No. 461"), self.box()
        self.client.force_login(self.custodian)
        r = self.client.get(reverse("registry:labels"))
        self.assertContains(r, "QCE of the NBC No. 461")
        self.assertContains(r, b2.box_id)
        r = self.client.get(reverse("registry:labels"), {"q": "QCE"})
        self.assertContains(r, b1.box_id)
        self.assertNotContains(r, b2.box_id)
        r = self.client.get(reverse("registry:labels") + f"?type=crmu&id={b1.pk}&id={b2.pk}")
        self.assertContains(r, 'class="label crmu"', count=2)

    def test_print_button_on_box_page_and_admin(self):
        b = self.box()
        self.client.force_login(self.officer)
        self.assertContains(self.client.get(b.get_absolute_url()), f"?ids={b.pk}")
        self.assertContains(self.client.get(reverse("admin:registry_box_change", args=[b.pk])), f"?ids={b.pk}")

    def test_university_name_replaces_placeholder(self):
        self.campus.university_name = "PARTIDO STATE UNIVERSITY"
        self.campus.save()
        b = self.box()
        self.client.force_login(self.officer)
        r = self.client.get(reverse("registry:labels"), {"type": "binder", "ids": b.pk})
        self.assertContains(r, "PARTIDO STATE UNIVERSITY")
        self.assertNotContains(r, "AGENCY / UNIVERSITY NAME")
        self.assertContains(self.client.get(reverse("registry:dashboard")), "PARTIDO STATE UNIVERSITY")
