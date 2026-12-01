"""QR codes rendered server-side as inline SVG (no outside service)."""
import io

import segno
from django.utils.safestring import mark_safe


def qr_svg(data, size_mm=30):
    """Return an <svg> element sized in millimetres, error correction M."""
    qr = segno.make(data, error="m", micro=False)
    buf = io.BytesIO()
    qr.save(buf, kind="svg", xmldecl=False, svgns=True, nl=False, border=4, dark="#000", light="#fff", omitsize=True)
    svg = buf.getvalue().decode("utf-8")
    svg = svg.replace("<svg ", f'<svg width="{size_mm}mm" height="{size_mm}mm" role="img" aria-label="QR code" shape-rendering="crispEdges" ', 1)
    return mark_safe(svg)
