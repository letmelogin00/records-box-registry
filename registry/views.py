import base64
import csv
import re

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Count, Max, Min, Q, Sum
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Box, Campus, Movement, RecordSeries
from .qr import fits, qr_svg

LABEL_TYPES = {
    # kind: (label, width mm, height mm, qr mm)
    "crmu": ("CRMU label", 50, 160, 26),
    "box": ("Storage box window", 100, 70, 32),
    "binder": ("Lever arch binder spine", 58, 190, 46),
    "magazine": ("Magazine file front", 80, 150, 40),
}


BOX_ID_RE = re.compile(r"[A-Za-z0-9]+-[A-Za-z0-9-]+-\d{4}-\d{4,}")


def extract_box_id(text):
    """Accept a typed box ID, a scanned text QR ("BOX 06-...", then details), or a scan-page link."""
    m = BOX_ID_RE.search(text or "")
    return m.group(0).upper() if m else (text or "").strip()


def visible_boxes(user):
    qs = Box.objects.select_related("series", "campus", "office")
    if not user.has_perm("registry.view_confidential"):
        qs = qs.exclude(access=Box.Access.CONFIDENTIAL)
    return qs


@login_required
def dashboard(request):
    q = request.GET.get("q", "").strip()
    if q:
        q = extract_box_id(q)
        box = visible_boxes(request.user).filter(box_id__iexact=q).first()
        if box:
            return redirect(box)
        messages.warning(request, f"No box with ID {q}.")
    boxes = visible_boxes(request.user)
    eligible = [b for b in boxes.filter(status=Box.Status.IN_STORAGE, series__retention_status=RecordSeries.Status.APPROVED) if b.is_eligible_now()]
    today = timezone.localdate()
    checked_out = boxes.filter(status=Box.Status.CHECKED_OUT).prefetch_related("movements")
    overdue = []
    for b in checked_out:
        last = b.movements.filter(action=Movement.Action.RETRIEVED).first()
        b.last_retrieval = last
        if last and last.expected_return and last.expected_return < today:
            overdue.append(b)
    stats = {
        "boxes": boxes.exclude(status__in=[Box.Status.DISPOSED, Box.Status.TRANSFERRED]).count(),
        "provisional": boxes.filter(series__retention_status=RecordSeries.Status.PROVISIONAL).exclude(status__in=[Box.Status.DISPOSED, Box.Status.TRANSFERRED]).count(),
        "eligible": len(eligible),
        "checked_out": checked_out.count(),
        "overdue": len(overdue),
        "series": RecordSeries.objects.count(),
    }
    recent = Movement.objects.select_related("box", "logged_by").filter(box__in=boxes)[:10]
    return render(request, "registry/dashboard.html", {"stats": stats, "checked_out": checked_out, "recent": recent, "q": q})


def scan(request, box_id):
    box = Box.objects.select_related("series", "campus", "office").filter(box_id=box_id).first()
    if not box:
        raise Http404("No such box.")
    if not box.can_view(request.user):
        if not request.user.is_authenticated:
            return render(request, "registry/scan_locked.html", {"box_id": box.box_id, "access": box.get_access_display()}, status=401)
        raise PermissionDenied("You don't have access to this box.")
    can_log = request.user.has_perm("registry.add_movement")
    last_out = box.movements.filter(action=Movement.Action.RETRIEVED).first() if box.status == Box.Status.CHECKED_OUT else None
    return render(request, "registry/scan.html", {
        "box": box,
        "folders": box.folders.all(),
        "movements": box.movements.select_related("logged_by")[:5],
        "can_log": can_log,
        "last_out": last_out,
        "can_edit": request.user.has_perm("registry.change_box"),
    })


@require_POST
@permission_required("registry.add_movement", raise_exception=True)
def log_movement(request, box_id):
    box = get_object_or_404(Box, box_id=box_id)
    if not box.can_view(request.user):
        raise PermissionDenied
    action = request.POST.get("action")
    if action not in (Movement.Action.RETRIEVED, Movement.Action.RETURNED):
        raise PermissionDenied("Unsupported action.")
    m = Movement(
        box=box,
        action=action,
        person=request.POST.get("person", "").strip(),
        person_office=request.POST.get("person_office", "").strip(),
        purpose=request.POST.get("purpose", "").strip(),
        expected_return=request.POST.get("expected_return") or None,
        logged_by=request.user,
    )
    try:
        m.full_clean()
        m.save()
        messages.success(request, f"{box.box_id}: {m.get_action_display().lower()} logged.")
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
    return redirect(box)


@login_required
def labels(request):
    kind = request.GET.get("type", "crmu")
    if kind not in LABEL_TYPES:
        kind = "crmu"
    raw = request.GET.get("ids", "").split(",") + request.GET.getlist("id")
    ids = [int(i) for i in raw if i.strip().isdigit()]
    if not ids:
        return pick_labels(request, kind)
    # The seal is a large text field: don't copy it into every box row.
    boxes = list(visible_boxes(request.user).filter(pk__in=ids).defer("campus__seal").order_by("box_id"))
    name, w, h, qr_mm = LABEL_TYPES[kind]
    for b in boxes:
        b.qr = qr_svg(fitted_payload(b, qr_mm), qr_mm)
    seal_codes = set(Campus.objects.exclude(seal="").values_list("code", flat=True))
    missing_seal = sorted({b.campus.code for b in boxes} - seal_codes)
    return render(request, "registry/labels.html", {"missing_seal": missing_seal, "seal_codes": seal_codes, "boxes": boxes, "kind": kind, "kind_name": name, "w": w, "h": h, "types": LABEL_TYPES, "ids": ",".join(map(str, ids))})


def pick_labels(request, kind):
    """Choose which boxes to print: search, tick, print."""
    q = request.GET.get("q", "").strip()
    qs = visible_boxes(request.user).exclude(status__in=[Box.Status.DISPOSED, Box.Status.TRANSFERRED])
    if q:
        qs = qs.filter(Q(box_id__icontains=q) | Q(title__icontains=q) | Q(series__title__icontains=q) | Q(series__code__iexact=q))
    total = qs.count()
    boxes = qs.order_by("-created_at")[:300]
    return render(request, "registry/label_pick.html", {"boxes": boxes, "total": total, "q": q, "kind": kind, "types": LABEL_TYPES})


def fitted_payload(box, qr_mm):
    """The box's QR payload, shortened if needed so the code still scans at qr_mm.

    Text-mode payloads grow with the title. Drop the location first, then shorten
    the title; the box ID always stays, so a scan can still find the full record.
    """
    data = box.qr_payload
    if fits(data, qr_mm) or settings.REGISTRY_QR_MODE == "link":
        return data
    lines = data.split("\n")
    if lines[-1].startswith("Location: "):
        lines = lines[:-1]
    title = lines[1] if len(lines) > 1 else ""
    while not fits("\n".join(lines), qr_mm) and len(title) > 12:
        title = title[: max(12, len(title) - 8)].rstrip()
        lines[1] = title + "..."
    data = "\n".join(lines)
    return data if fits(data, qr_mm) else lines[0]


@login_required
def seal(request, code):
    """The campus seal for labels, from the database (so backups include it)."""
    campus = get_object_or_404(Campus, code=code)
    if not campus.seal.startswith("data:"):
        raise Http404("No seal uploaded.")
    head, b64 = campus.seal.split(",", 1)
    resp = HttpResponse(base64.b64decode(b64), content_type=head[5:].split(";")[0])
    resp["Cache-Control"] = "max-age=300"
    return resp


@login_required
@permission_required("registry.view_disposalbatch", raise_exception=True)
def disposal_report(request):
    boxes = [b for b in visible_boxes(request.user).filter(status=Box.Status.IN_STORAGE, series__retention_status=RecordSeries.Status.APPROVED).order_by("series__code", "box_id") if b.is_eligible_now()]
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="eligible-for-disposal-{timezone.localdate()}.csv"'
        w = csv.writer(resp)
        w.writerow(["Box ID", "Series ID", "Records series title", "Source", "Item no.", "Inclusive dates", "Retention (yrs)", "Final disposition", "Eligible after", "Volume (cu. m)", "Location"])
        for b in boxes:
            s = b.series
            w.writerow([b.box_id, s.code, s.title, s.get_retention_source_display(), s.source_reference, b.dates_display, s.total_retention, s.get_final_disposition_display(), f"Dec {b.eligible_year}", b.volume_cu_m or "", b.location])
        return resp
    return render(request, "registry/disposal.html", {"boxes": boxes})


@login_required
def series_inventory(request):
    live = ~Q(boxes__status__in=[Box.Status.DISPOSED, Box.Status.TRANSFERRED])
    rows = RecordSeries.objects.select_related("office").annotate(
        n_boxes=Count("boxes", filter=live),
        volume=Sum("boxes__volume_cu_m", filter=live),
        earliest=Min("boxes__date_from", filter=live),
        latest=Max("boxes__date_to", filter=live),
    )
    if request.GET.get("format") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="series-inventory-{timezone.localdate()}.csv"'
        w = csv.writer(resp)
        w.writerow(["Series ID", "Records series title", "Description", "Office", "No. of boxes", "Volume (cu. m)", "Earliest date", "Latest date", "Retention source", "Source reference", "Active (yrs)", "Storage (yrs)", "Final disposition", "Retention status"])
        for s in rows:
            w.writerow([s.code, s.title, s.description, s.office.code if s.office else "", s.n_boxes, s.volume or "", s.earliest or "", s.latest or "", s.get_retention_source_display(), s.source_reference, s.active_years or "", s.storage_years or "", s.get_final_disposition_display(), s.get_retention_status_display()])
        return resp
    return render(request, "registry/series_inventory.html", {"rows": rows})
