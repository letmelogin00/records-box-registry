from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone


# USB QR scanners type what they read like a keyboard and often garble
# characters outside plain ASCII, so the punctuation we add is kept plain.
QR_PUNCTUATION = str.maketrans({"–": "-", "—": "-", "·": ",", "‘": "'", "’": "'", "“": '"', "”": '"', "…": "..."})


def qr_text(text):
    return text.replace(" · ", ", ").translate(QR_PUNCTUATION)


def current_year():
    return timezone.localdate().year


class Campus(models.Model):
    code = models.CharField(max_length=10, unique=True, help_text="Short code used in box IDs, e.g. 06.")
    name = models.CharField(max_length=200, help_text="As printed on labels, e.g. SAN JOSE CAMPUS.")
    # Label header, printed top to bottom under the seal.
    university_name = models.CharField(max_length=200, blank=True)
    college_name = models.CharField(max_length=200, blank=True)
    unit_name = models.CharField(max_length=200, blank=True, default="CAMPUS RECORDS MANAGEMENT UNIT")
    # Stored in the database (not as a file) so the daily database backup includes it.
    seal = models.TextField(blank=True, editable=False, help_text="data: URI of the seal image")

    class Meta:
        ordering = ["code"]
        verbose_name_plural = "campuses"

    def __str__(self):
        return f"{self.code} · {self.name}"


class Office(models.Model):
    campus = models.ForeignKey(Campus, on_delete=models.PROTECT, related_name="offices")
    code = models.CharField(max_length=20, help_text="Upper-case letters/digits, e.g. ADMIN.")
    name = models.CharField(max_length=200)

    class Meta:
        ordering = ["campus__code", "code"]
        constraints = [models.UniqueConstraint(fields=["campus", "code"], name="unique_office_code_per_campus")]

    def __str__(self):
        return f"{self.code} · {self.name}"

    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)


class RecordSeries(models.Model):
    class Source(models.TextChoices):
        GRDS = "GRDS", "GRDS"
        AGENCY_RDS = "AGENCY_RDS", "Agency RDS"
        ISO = "ISO", "ISO procedure"
        NONE = "NONE", "None yet"

    class Disposition(models.TextChoices):
        DISPOSE = "DISPOSE", "Dispose"
        PERMANENT = "PERMANENT", "Permanent"
        TRANSFER = "TRANSFER", "Transfer to NAP"

    class Status(models.TextChoices):
        PROVISIONAL = "PROVISIONAL", "Provisional"
        APPROVED = "APPROVED", "Approved"

    # Only these sources are disposal authority. An internal ISO procedure is not.
    AUTHORITATIVE_SOURCES = {Source.GRDS, Source.AGENCY_RDS}

    code = models.CharField("series ID", max_length=20, unique=True, help_text="e.g. S-001")
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True)
    office = models.ForeignKey(Office, on_delete=models.PROTECT, null=True, blank=True, related_name="series")
    retention_source = models.CharField(max_length=20, choices=Source.choices, default=Source.NONE)
    source_reference = models.CharField(max_length=120, blank=True, help_text="GRDS/RDS item no. or procedure no.")
    active_years = models.PositiveSmallIntegerField(null=True, blank=True)
    storage_years = models.PositiveSmallIntegerField(null=True, blank=True)
    final_disposition = models.CharField(max_length=20, choices=Disposition.choices, default=Disposition.DISPOSE)
    retention_status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROVISIONAL)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    utility_administrative = models.BooleanField("administrative (Adm)", default=False)
    utility_fiscal = models.BooleanField("fiscal (F)", default=False)
    utility_legal = models.BooleanField("legal (L)", default=False)
    utility_archival = models.BooleanField("archival (Arc)", default=False)
    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["code"]
        verbose_name = "records series"
        verbose_name_plural = "records series"
        permissions = [("approve_series", "Can mark a series' retention as Approved")]

    def __str__(self):
        return f"{self.code} · {self.title}"

    @property
    def total_retention(self):
        if self.active_years is None and self.storage_years is None:
            return None
        return (self.active_years or 0) + (self.storage_years or 0)

    @property
    def time_value(self):
        """NAP time value: P (permanent) for series kept or transferred to NAP, else T (temporary)."""
        return "P" if self.final_disposition in (self.Disposition.PERMANENT, self.Disposition.TRANSFER) else "T"

    @property
    def time_value_display(self):
        return "Permanent" if self.time_value == "P" else "Temporary"

    @property
    def retention_reference(self):
        if self.retention_source == self.Source.NONE:
            return "No RDS item yet"
        return f"{self.get_retention_source_display()} {self.source_reference}".strip()

    @property
    def utility_value(self):
        flags = [("Adm", self.utility_administrative), ("F", self.utility_fiscal), ("L", self.utility_legal), ("Arc", self.utility_archival)]
        return " / ".join(code for code, on in flags if on)

    @property
    def is_approved(self):
        return self.retention_status == self.Status.APPROVED

    def approval_problems(self):
        """Reasons this series cannot be Approved. Empty list = OK."""
        problems = []
        if self.retention_source not in self.AUTHORITATIVE_SOURCES:
            problems.append("Retention source must be GRDS or an approved Agency RDS. An ISO procedure is not NAP authority.")
        if not self.source_reference.strip():
            problems.append("Enter the GRDS/RDS item number in Source reference.")
        if self.final_disposition != self.Disposition.PERMANENT and not self.total_retention:
            problems.append("Enter the retention period (active and/or storage years).")
        return problems

    def clean(self):
        if self.is_approved:
            problems = self.approval_problems()
            if problems:
                raise ValidationError({"retention_status": problems})


class Box(models.Model):
    class Container(models.TextChoices):
        STORAGE_BOX = "BOX", "Storage box"
        BINDER = "BINDER", "Lever arch binder"
        MAGAZINE = "MAGAZINE", "Magazine file"

    class Medium(models.TextChoices):
        PAPER = "PAPER", "Paper"
        ELECTRONIC = "ELECTRONIC", "Electronic (CD/DVD/USB)"
        MICROFILM = "MICROFILM", "Microfilm"
        AUDIOVISUAL = "AUDIOVISUAL", "Audio-visual"
        PHOTO = "PHOTO", "Photographs"
        MIXED = "MIXED", "Mixed"

    class Access(models.TextChoices):
        PUBLIC = "PUBLIC", "Public"
        RESTRICTED = "RESTRICTED", "Restricted"
        CONFIDENTIAL = "CONFIDENTIAL", "Confidential"

    class Status(models.TextChoices):
        IN_STORAGE = "IN_STORAGE", "In storage"
        CHECKED_OUT = "CHECKED_OUT", "Checked out"
        DISPOSED = "DISPOSED", "Disposed"
        TRANSFERRED = "TRANSFERRED", "Transferred to NAP"

    box_id = models.CharField("box ID", max_length=60, unique=True, editable=False)
    campus = models.ForeignKey(Campus, on_delete=models.PROTECT, related_name="boxes")
    office = models.ForeignKey(Office, on_delete=models.PROTECT, related_name="boxes")
    year = models.PositiveSmallIntegerField("year boxed", default=current_year)
    seq = models.PositiveIntegerField("sequence no.", blank=True, help_text="Leave blank to take the next free number.")
    container = models.CharField(max_length=20, choices=Container.choices, default=Container.STORAGE_BOX)
    series = models.ForeignKey(RecordSeries, on_delete=models.PROTECT, related_name="boxes")
    title = models.CharField("title on label", max_length=300, blank=True,
                             help_text="Full title of the records in this box, e.g. QCE of the NBC No. 461. Leave blank to use the series title.")
    records_medium = models.CharField(max_length=20, choices=Medium.choices, default=Medium.PAPER)
    date_from = models.DateField("inclusive date from")
    date_to = models.DateField("inclusive date to")
    access = models.CharField(max_length=20, choices=Access.choices, default=Access.RESTRICTED)
    building = models.CharField(max_length=40, blank=True)
    room = models.CharField(max_length=40, blank=True)
    rack = models.CharField(max_length=40, blank=True)
    shelf = models.CharField(max_length=40, blank=True)
    volume_cu_m = models.DecimalField("volume (cu. m)", max_digits=6, decimal_places=3, null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.IN_STORAGE)
    labelled_on = models.DateField(null=True, blank=True)
    checked_by = models.CharField(max_length=200, blank=True, help_text="Leave blank to write it on the printed label by hand.")
    date_checked = models.DateField(null=True, blank=True, help_text="Leave blank to write it on the printed label by hand.")
    custodian = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="custodian_of")
    remarks = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-year", "campus__code", "office__code", "seq"]
        verbose_name_plural = "boxes"
        constraints = [models.UniqueConstraint(fields=["campus", "office", "year", "seq"], name="unique_box_sequence")]
        permissions = [("view_confidential", "Can view confidential boxes")]

    def __str__(self):
        return self.box_id or "(new box)"

    # --- identity ---------------------------------------------------------
    @staticmethod
    def make_box_id(campus_code, office_code, year, seq):
        return f"{campus_code}-{office_code}-{year}-{seq:04d}"

    def clean(self):
        errors = {}
        if self.date_from and self.date_to and self.date_to < self.date_from:
            errors["date_to"] = "Must be on or after the 'date from'."
        if self.office_id and self.campus_id and self.office.campus_id != self.campus_id:
            errors["office"] = "This office belongs to a different campus."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        with transaction.atomic():
            if not self.seq:
                # Lock the office row so two custodians can't take the same number.
                Office.objects.select_for_update().get(pk=self.office_id)
                last = Box.objects.filter(campus_id=self.campus_id, office_id=self.office_id, year=self.year).aggregate(m=Max("seq"))["m"]
                self.seq = (last or 0) + 1
            self.box_id = self.make_box_id(self.campus.code, self.office.code, self.year, self.seq)
            super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("registry:scan", args=[self.box_id])

    @property
    def scan_url(self):
        return settings.REGISTRY_BASE_URL + self.get_absolute_url()

    @property
    def qr_payload(self):
        """What the label's QR code contains (see REGISTRY_QR_MODE)."""
        if settings.REGISTRY_QR_MODE == "link":
            return self.scan_url
        # One item per line, so a phone shows it as a readable list. The agency
        # name is printed on the label, so it's left out to keep the code small.
        # Line 1 is always the box ID and line 2 the title (see views.fitted_payload).
        head = f"BOX {self.box_id}"
        if self.access == self.Access.CONFIDENTIAL:
            return f"{head}\nCONFIDENTIAL - ask the Records Officer"
        lines = [
            head,
            self.label_title,
            f"Period: {self.dates_display}",
            f"Retention: {self.retention_line}",
            f"Disposal: {self.disposal_text}",
        ]
        # No location: boxes get moved, and a printed QR can't be updated.
        # Look the box up by its ID for where it is now.
        return qr_text("\n".join(lines))

    @property
    def volume_display(self):
        if self.volume_cu_m is None:
            return ""
        from decimal import Decimal
        v = Decimal(str(self.volume_cu_m)).normalize()
        return f"{v:f} cu. m"

    @property
    def label_title(self):
        return self.title.strip() or self.series.title

    # --- retention --------------------------------------------------------
    @property
    def retention_years(self):
        return self.series.total_retention

    @property
    def eligible_year(self):
        s = self.series
        if not s.is_approved or s.final_disposition == RecordSeries.Disposition.PERMANENT or not s.total_retention:
            return None
        return self.date_to.year + s.total_retention

    @property
    def disposal_text(self):
        s = self.series
        if s.final_disposition == RecordSeries.Disposition.PERMANENT:
            return "PERMANENT – DO NOT DISPOSE"
        if not s.is_approved:
            return "PROVISIONAL – DO NOT DISPOSE"
        if self.eligible_year is None:
            return "RETENTION NOT SET – DO NOT DISPOSE"
        if s.final_disposition == RecordSeries.Disposition.TRANSFER:
            return f"Transfer to NAP after Dec {self.eligible_year}"
        return f"Eligible for disposal after Dec {self.eligible_year}"

    def is_eligible_now(self, today=None):
        today = today or timezone.localdate()
        y = self.eligible_year
        return y is not None and y < today.year and self.status == self.Status.IN_STORAGE

    @property
    def retention_line(self):
        s = self.series
        ref = s.retention_reference
        if s.final_disposition == RecordSeries.Disposition.PERMANENT:
            yrs = "permanent"
        else:
            yrs = f"{s.total_retention} yrs" if s.total_retention else "retention not set"
        return f"{ref} · {yrs} ({s.get_retention_status_display()})"

    @property
    def location(self):
        parts = [("Bldg", self.building), ("Rm", self.room), ("Rack", self.rack), ("Shelf", self.shelf)]
        return " · ".join(f"{k} {v}" for k, v in parts if v)

    @property
    def dates_display(self):
        return f"{self.date_from:%b %Y} – {self.date_to:%b %Y}"

    # --- access -----------------------------------------------------------
    def can_view(self, user):
        if self.access == self.Access.PUBLIC:
            return True
        if not user.is_authenticated:
            return False
        if self.access == self.Access.CONFIDENTIAL:
            return user.has_perm("registry.view_confidential")
        return user.has_perm("registry.view_box")


class Folder(models.Model):
    box = models.ForeignKey(Box, on_delete=models.CASCADE, related_name="folders")
    number = models.PositiveSmallIntegerField("folder no.")
    description = models.CharField(max_length=400)
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True)
    pages = models.PositiveIntegerField(null=True, blank=True)
    contains_personal_data = models.BooleanField(default=False)
    remarks = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["box", "number"]
        constraints = [models.UniqueConstraint(fields=["box", "number"], name="unique_folder_number_per_box")]

    def __str__(self):
        return f"{self.box} / {self.number:02d}"


class Movement(models.Model):
    class Action(models.TextChoices):
        LABELLED = "LABELLED", "Labelled"
        RETRIEVED = "RETRIEVED", "Retrieved"
        RETURNED = "RETURNED", "Returned"
        RELOCATED = "RELOCATED", "Relocated"
        DISPOSED = "DISPOSED", "Disposed"
        TRANSFERRED = "TRANSFERRED", "Transferred to NAP"

    # What each action does to the box's status.
    STATUS_AFTER = {
        Action.RETRIEVED: Box.Status.CHECKED_OUT,
        Action.RETURNED: Box.Status.IN_STORAGE,
        Action.DISPOSED: Box.Status.DISPOSED,
        Action.TRANSFERRED: Box.Status.TRANSFERRED,
    }

    box = models.ForeignKey(Box, on_delete=models.PROTECT, related_name="movements")
    action = models.CharField(max_length=20, choices=Action.choices)
    person = models.CharField("person (who has the box)", max_length=200, blank=True)
    person_office = models.CharField("person's office", max_length=200, blank=True)
    purpose = models.CharField("purpose / reference", max_length=300, blank=True)
    expected_return = models.DateField(null=True, blank=True)
    logged_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    logged_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-logged_at"]

    def __str__(self):
        return f"{self.box} · {self.get_action_display()} · {self.logged_at:%Y-%m-%d}"

    def clean(self):
        if not self.box_id:
            return
        status = self.box.status
        if status in (Box.Status.DISPOSED, Box.Status.TRANSFERRED):
            raise ValidationError("This box has left storage permanently; no further movements can be logged.")
        if self.action == self.Action.RETRIEVED and status == Box.Status.CHECKED_OUT:
            raise ValidationError("This box is already checked out. Log its return first.")
        if self.action == self.Action.RETURNED and status != Box.Status.CHECKED_OUT:
            raise ValidationError("This box is not checked out.")
        if self.action == self.Action.RETRIEVED and not self.person:
            raise ValidationError({"person": "Record who took the box."})

    def save(self, *args, **kwargs):
        with transaction.atomic():
            super().save(*args, **kwargs)
            new_status = self.STATUS_AFTER.get(self.action)
            if new_status:
                Box.objects.filter(pk=self.box_id).update(status=new_status, updated_at=timezone.now())


class DisposalBatch(models.Model):
    class Method(models.TextChoices):
        SHREDDING = "SHREDDING", "Shredding"
        PULPING = "PULPING", "Pulping"
        OTHER = "OTHER", "Other"

    request_reference = models.CharField("Request for Authority to Dispose ref. no.", max_length=100)
    nap_authority_no = models.CharField("NAP authority no.", max_length=100, blank=True)
    nap_authority_date = models.DateField("NAP authority date", null=True, blank=True)
    method = models.CharField(max_length=20, choices=Method.choices, blank=True)
    disposed_on = models.DateField(null=True, blank=True)
    witnessed_by = models.CharField(max_length=300, blank=True)
    boxes = models.ManyToManyField(Box, related_name="disposal_batches", blank=True)
    remarks = models.TextField(blank=True)
    finalized_at = models.DateTimeField(null=True, blank=True, editable=False)
    finalized_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", editable=False)

    class Meta:
        ordering = ["-id"]
        verbose_name_plural = "disposal batches"

    def __str__(self):
        return self.request_reference

    def finalize_problems(self):
        problems = []
        if self.finalized_at:
            problems.append("Already finalized.")
        for field in ("nap_authority_no", "nap_authority_date", "method", "disposed_on", "witnessed_by"):
            if not getattr(self, field):
                problems.append(f"{self._meta.get_field(field).verbose_name.capitalize()} is required.")
        if not self.boxes.exists():
            problems.append("Add the boxes covered by the NAP authority.")
        for box in self.boxes.select_related("series"):
            if box.status != Box.Status.IN_STORAGE:
                problems.append(f"{box.box_id} is not in storage ({box.get_status_display()}).")
            elif not box.is_eligible_now(self.disposed_on):
                problems.append(f"{box.box_id} is not eligible for disposal ({box.disposal_text}).")
        return problems

    def finalize(self, user):
        problems = self.finalize_problems()
        if problems:
            raise ValidationError(problems)
        with transaction.atomic():
            for box in self.boxes.select_related("series"):
                transfer = box.series.final_disposition == RecordSeries.Disposition.TRANSFER
                Movement.objects.create(
                    box=box,
                    action=Movement.Action.TRANSFERRED if transfer else Movement.Action.DISPOSED,
                    purpose=f"{self.request_reference} / NAP {self.nap_authority_no} / {self.get_method_display()}",
                    person=self.witnessed_by,
                    logged_by=user,
                )
            self.finalized_at = timezone.now()
            self.finalized_by = user
            self.save(update_fields=["finalized_at", "finalized_by"])
