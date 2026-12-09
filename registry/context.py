from django.conf import settings


def agency_name():
    """REGISTRY_AGENCY_NAME if set, else the university name entered in Admin > Campuses."""
    if settings.AGENCY_NAME:
        return settings.AGENCY_NAME
    from .models import Campus
    return Campus.objects.exclude(university_name="").values_list("university_name", flat=True).first() or ""


def registry_settings(request):
    return {"AGENCY_NAME": agency_name()}
