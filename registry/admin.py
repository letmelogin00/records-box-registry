import base64

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import ValidationError
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from .models import Box, Campus, DisposalBatch, Folder, Movement, Office, RecordSeries

admin.site.site_header = "Records Box Registry"
admin.site.site_title = "Records Box Registry"
admin.site.index_title = "Records management"


SEAL_MAX_BYTES = 2 * 1024 * 1024
SEAL_TYPES = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}


class CampusForm(forms.ModelForm):
    seal_upload = forms.FileField(label="Seal image", required=False,
                                  help_text="PNG or JPG, up to 2 MB. About 400×400 pixels is enough for a 15 mm print.")
    remove_seal = forms.BooleanField(required=False, label="Remove the current seal")

    class Meta:
        model = Campus
        fields = ["code", "name", "university_name", "college_name", "unit_name"]

    def clean_seal_upload(self):
        f = self.cleaned_data.get("seal_upload")
        if not f:
            return None
        if f.size > SEAL_MAX_BYTES:
            raise forms.ValidationError("The image is larger than 2 MB. Save a smaller copy and upload that.")
        data = f.read()
        mime = next((m for magic, m in SEAL_TYPES.items() if data.startswith(magic)), None)
        if not mime:
            raise forms.ValidationError("Upload a PNG or JPG image.")
        return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")

    def save(self, commit=True):
        obj = super().save(commit=False)
        if self.cleaned_data.get("seal_upload"):
            obj.seal = self.cleaned_data["seal_upload"]
        elif self.cleaned_data.get("remove_seal"):
            obj.seal = ""
        if commit:
            obj.save()
        return obj


@admin.register(Campus)
class CampusAdmin(admin.ModelAdmin):
    form = CampusForm
    list_display = ["code", "name", "has_seal"]
    readonly_fields = ["seal_preview"]
    fieldsets = [
        (None, {"fields": ["code", "name"]}),
        ("Label header", {
            "fields": ["university_name", "college_name", "unit_name", "seal_preview", "seal_upload", "remove_seal"],
            "description": "Printed at the top of the CRMU label, in this order: seal, university, college, campus name, unit.",
        }),
    ]

    @admin.display(boolean=True, description="seal")
    def has_seal(self, obj):
        return bool(obj.seal)

    @admin.display(description="current seal")
    def seal_preview(self, obj):
        if not obj or not obj.seal:
            return "None uploaded."
        return format_html('<img src="{}" alt="Seal" style="width:90px;height:90px;object-fit:contain">', reverse("registry:seal", args=[obj.code]))


@admin.register(Office)
class OfficeAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "campus"]
    list_filter = ["campus"]
    search_fields = ["code", "name"]


@admin.register(RecordSeries)
class RecordSeriesAdmin(admin.ModelAdmin):
    list_display = ["code", "title", "office", "retention_source", "source_reference", "total_retention", "final_disposition", "status_badge"]
    list_filter = ["retention_status", "retention_source", "final_disposition", "office"]
    search_fields = ["code", "title", "source_reference"]
    readonly_fields = ["approved_by", "approved_at", "time_value"]
    fieldsets = [
        (None, {"fields": ["code", "title", "description", "office"]}),
        ("Retention", {
            "fields": ["retention_source", "source_reference", ("active_years", "storage_years"), "final_disposition", "time_value", "retention_status", "approved_by", "approved_at"],
            "description": "Only a Records Officer can set status to Approved, and only for GRDS or an approved Agency RDS item. Until then every label says PROVISIONAL – DO NOT DISPOSE.",
        }),
        ("Utility value", {
            "fields": [("utility_administrative", "utility_fiscal", "utility_legal", "utility_archival")],
            "description": "Tick every value that applies, as in the Records Inventory and Appraisal.",
        }),
        (None, {"fields": ["remarks"]}),
    ]

    @admin.display(description="time value")
    def time_value(self, obj):
        return f"{obj.time_value} ({obj.time_value_display}) · follows the final disposition"

    @admin.display(description="status", ordering="retention_status")
    def status_badge(self, obj):
        colour = "#0f5c4f" if obj.is_approved else "#7a2e1d"
        return format_html('<b style="color:{}">{}</b>', colour, obj.get_retention_status_display())

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj))
        if not request.user.has_perm("registry.approve_series"):
            ro.append("retention_status")
        return ro

    def save_model(self, request, obj, form, change):
        was_approved = change and RecordSeries.objects.filter(pk=obj.pk, retention_status=RecordSeries.Status.APPROVED).exists()
        if obj.is_approved and not was_approved:
            obj.approved_by = request.user
            obj.approved_at = timezone.now()
        elif not obj.is_approved:
            obj.approved_by = None
            obj.approved_at = None
        elif was_approved and form.changed_data and set(form.changed_data) & {"retention_source", "source_reference", "active_years", "storage_years", "final_disposition"}:
            # Retention terms changed on an approved series: it needs re-approval.
            if not request.user.has_perm("registry.approve_series"):
                obj.retention_status = RecordSeries.Status.PROVISIONAL
                obj.approved_by = None
                obj.approved_at = None
                messages.warning(request, "Retention terms changed, so the series is back to Provisional until a Records Officer approves it.")
            else:
                obj.approved_by = request.user
                obj.approved_at = timezone.now()
        super().save_model(request, obj, form, change)


class FolderInline(admin.TabularInline):
    model = Folder
    extra = 1
    fields = ["number", "description", "date_from", "date_to", "pages", "contains_personal_data", "remarks"]


class MovementInline(admin.TabularInline):
    model = Movement
    extra = 0
    can_delete = False
    fields = ["logged_at", "action", "person", "person_office", "purpose", "expected_return", "logged_by"]
    readonly_fields = fields
    show_change_link = True

    def has_add_permission(self, request, obj=None):
        return False


class RetentionStatusFilter(admin.SimpleListFilter):
    title = "retention status"
    parameter_name = "retention"

    def lookups(self, request, model_admin):
        return [("approved", "Approved"), ("provisional", "Provisional")]

    def queryset(self, request, qs):
        if self.value() == "approved":
            return qs.filter(series__retention_status=RecordSeries.Status.APPROVED)
        if self.value() == "provisional":
            return qs.filter(series__retention_status=RecordSeries.Status.PROVISIONAL)
        return qs


@admin.register(Box)
class BoxAdmin(admin.ModelAdmin):
    list_display = ["box_id", "container", "label_title", "dates_display", "access", "location", "status", "disposal_text"]
    list_filter = ["status", "access", "container", RetentionStatusFilter, "campus", "office", "year", "series"]
    search_fields = ["box_id", "title", "series__title", "series__code", "folders__description", "remarks"]
    list_select_related = ["series", "campus", "office"]
    autocomplete_fields = ["series"]
    inlines = [FolderInline, MovementInline]
    actions = ["print_crmu_labels", "print_box_labels", "print_binder_labels", "print_magazine_labels"]
    readonly_fields = ["box_id", "print_label", "status", "disposal_text", "eligible_year", "qr_link"]
    fieldsets = [
        ("Identity", {"fields": [("box_id", "print_label"), ("campus", "office"), ("year", "seq"), "container"],
                      "description": "Box ID = campus-office-year-sequence. It cannot be changed once saved, because it is printed on the label."}),
        ("Records", {"fields": ["series", "title", ("date_from", "date_to"), "records_medium", "access", "volume_cu_m"]}),
        ("Retention", {"fields": ["disposal_text", "eligible_year"]}),
        ("Storage", {"fields": [("building", "room", "rack", "shelf"), "status", "labelled_on", "custodian", "qr_link"]}),
        ("Checked", {"fields": [("checked_by", "date_checked")],
                     "description": "Printed on the label. Leave blank to fill in by hand."}),
        (None, {"fields": ["remarks"]}),
    ]

    def get_readonly_fields(self, request, obj=None):
        ro = list(super().get_readonly_fields(request, obj))
        if obj:
            ro += ["campus", "office", "year", "seq"]
        return ro

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if not request.user.has_perm("registry.view_confidential"):
            qs = qs.exclude(access=Box.Access.CONFIDENTIAL)
        return qs

    @admin.display(description="title", ordering="title")
    def label_title(self, obj):
        return obj.label_title

    @admin.display(description="dates")
    def dates_display(self, obj):
        return obj.dates_display

    @admin.display(description="disposal")
    def disposal_text(self, obj):
        return obj.disposal_text

    @admin.display(description="label")
    def print_label(self, obj):
        if not obj or not obj.pk:
            return "Save the box first."
        return format_html('<a class="button" href="{}?ids={}" target="_blank" rel="noopener">Print label</a>', reverse("registry:labels"), obj.pk)

    @admin.display(description="scan page")
    def qr_link(self, obj):
        if not obj.pk:
            return "Available after saving."
        return format_html('<a href="{}" target="_blank">{}</a>', obj.get_absolute_url(), obj.scan_url)

    def _print(self, request, queryset, kind):
        ids = ",".join(str(pk) for pk in queryset.values_list("pk", flat=True))
        return HttpResponseRedirect(f"{reverse('registry:labels')}?type={kind}&ids={ids}")

    @admin.action(description="Print labels: CRMU label (50×160 mm)")
    def print_crmu_labels(self, request, queryset):
        return self._print(request, queryset, "crmu")

    @admin.action(description="Print labels: storage box (100×70 mm)")
    def print_box_labels(self, request, queryset):
        return self._print(request, queryset, "box")

    @admin.action(description="Print labels: binder spine (58×190 mm)")
    def print_binder_labels(self, request, queryset):
        return self._print(request, queryset, "binder")

    @admin.action(description="Print labels: magazine file (80×150 mm)")
    def print_magazine_labels(self, request, queryset):
        return self._print(request, queryset, "magazine")


@admin.register(Folder)
class FolderAdmin(admin.ModelAdmin):
    list_display = ["box", "number", "description", "date_from", "date_to", "pages", "contains_personal_data"]
    search_fields = ["box__box_id", "description"]
    list_filter = ["contains_personal_data"]
    autocomplete_fields = ["box"]

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        if not request.user.has_perm("registry.view_confidential"):
            qs = qs.exclude(box__access=Box.Access.CONFIDENTIAL)
        return qs


@admin.register(Movement)
class MovementAdmin(admin.ModelAdmin):
    list_display = ["logged_at", "box", "action", "person", "person_office", "expected_return", "logged_by"]
    list_filter = ["action"]
    search_fields = ["box__box_id", "person", "purpose"]
    autocomplete_fields = ["box"]
    readonly_fields = ["logged_by"]
    date_hierarchy = "logged_at"

    # The movement log is an audit trail: entries can be added, never edited or deleted.
    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        obj.logged_by = request.user
        super().save_model(request, obj, form, change)


@admin.register(DisposalBatch)
class DisposalBatchAdmin(admin.ModelAdmin):
    list_display = ["request_reference", "nap_authority_no", "disposed_on", "box_count", "finalized_at"]
    filter_horizontal = ["boxes"]
    readonly_fields = ["finalized_at", "finalized_by"]
    actions = ["finalize"]

    @admin.display(description="boxes")
    def box_count(self, obj):
        return obj.boxes.count()

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.finalized_at:
            return [f.name for f in obj._meta.fields] + ["boxes"]
        return super().get_readonly_fields(request, obj)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "boxes":
            kwargs["queryset"] = Box.objects.filter(status=Box.Status.IN_STORAGE, series__retention_status=RecordSeries.Status.APPROVED).select_related("series")
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.action(description="Finalize: mark boxes disposed / transferred (needs NAP authority)", permissions=["change"])
    def finalize(self, request, queryset):
        for batch in queryset:
            try:
                batch.finalize(request.user)
                self.message_user(request, f"{batch}: {batch.boxes.count()} boxes recorded as disposed/transferred.", messages.SUCCESS)
            except ValidationError as e:
                self.message_user(request, f"{batch} not finalized: " + " ".join(e.messages), messages.ERROR)
