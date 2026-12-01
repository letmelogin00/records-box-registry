from django.conf import settings


def registry_settings(request):
    return {"AGENCY_NAME": settings.AGENCY_NAME}
