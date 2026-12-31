"""Protect editable regions in browser mission images before vision inference."""
import base64
import io
import math


# Never return the field contents. Cover the outer frame when the coordinates
# are local to a child document or the document cannot be inspected.
LAYOUT = """
const boxes = [], seen = new Set();
for (const {el,frames} of __xodCollect('input,textarea,[contenteditable],[role=textbox],iframe')) {
    if (el.localName === 'input' && ['hidden','button','submit','reset','checkbox','radio','image','range','color'].includes(el.type)) continue;
    if (el.localName === 'iframe' && el.contentDocument) continue;
    const region = frames[0] || el;
    if (seen.has(region)) continue;
    seen.add(region);
    for (const rect of region.getClientRects()) {
        if (rect.width && rect.height && rect.right>0 && rect.bottom>0 &&
            rect.left<innerWidth && rect.top<innerHeight) {
            if (boxes.length >= 256) return null;
            boxes.push([rect.left,rect.top,rect.right,rect.bottom]);
        }
    }
}
const v = visualViewport;
if (!v || v.scale !== 1 || v.offsetLeft || v.offsetTop) return null;
return {url:location.href, document:performance.timeOrigin, x:scrollX, y:scrollY,
        width:innerWidth, height:innerHeight, boxes};
"""


def mask(data, layout, fmt, quality):
    """Map CSS pixels to the actual capture scale, padding for JPEG block bleed."""
    if not layout["boxes"]:
        return data
    from PIL import Image, ImageDraw
    with Image.open(io.BytesIO(base64.b64decode(data, validate=True))) as frame:
        sx, sy = frame.width/layout["width"], frame.height/layout["height"]
        if not math.isclose(sx, sy, rel_tol=.01):
            return None
        image = frame.convert("RGB")
        draw = ImageDraw.Draw(image)
        for left, top, right, bottom in layout["boxes"]:
            draw.rectangle((math.floor(left*sx)-16, math.floor(top*sy)-16,
                            math.ceil(right*sx)+16, math.ceil(bottom*sy)+16), fill=(80,84,90))
        out = io.BytesIO()
        image.save(out, format=fmt, quality=quality)
        return base64.b64encode(out.getvalue()).decode("ascii")
