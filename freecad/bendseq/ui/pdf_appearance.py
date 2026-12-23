"""Print-only typography and palette. Never changes machine geometry or Qt's theme."""
import re

PDF_STYLE = """
body, td, th { font-family: sans-serif; font-size: 13px; color: #192633; }
h1 { font-size: 25px; margin: 0 0 7px 0; }
h2 { font-size: 17px; margin: 6px 0 2px 0; color: #155da5; }
p { margin: 2px 0; }
.muted { color: #485e72; font-size: 12px; }
th { background-color: #e5eef9; color: #174e82; }
"""

DEFAULT_TEXT = "#192633"
DEFAULT_ACCENT = "#105fb7"
FONT_FAMILIES = ("sans-serif", "serif", "monospace")
# Normal foreground ink must contrast even on the darkest standard title cell.
INK_BACKGROUND = "#dceafb"
_HEX = re.compile(r"#[0-9a-fA-F]{6}\Z")
_FONT_SIZE = re.compile(r"(font-size\s*:\s*)(\d+(?:\.\d+)?)px", re.I)
_FAMILY = re.compile(r"(font-family\s*:\s*)sans-serif\b", re.I)
_COLOR = re.compile(r"#[0-9a-fA-F]{6}\b")
_TAG = re.compile(r"<[^>]+>")
_STYLE = re.compile(r'(\bstyle=")([^"]*)(")', re.I)
_BG = re.compile(r'(\bbgcolor=")(#[0-9a-fA-F]{6})(")', re.I)
_TEXT_INKS = {"#192633", "#485e72", "#172638"}
_ACCENT_INKS = {"#105fb7", "#155da5", "#0071e3", "#174e82"}
# Warning reds and ambers (and bend/segment identities) are not theme accents.


def _rgb(value):
    return tuple(int(value[i:i+2],16) / 255 for i in (1,3,5))


def _luminance(value):
    def linear(c):
        return c/12.92 if c <= .04045 else ((c+.055)/1.055)**2.4
    return sum(a*linear(b) for a,b in zip((.2126,.7152,.0722),_rgb(value)))


def valid_ink(value):
    return (isinstance(value,str) and bool(_HEX.fullmatch(value)) and
            (_luminance(INK_BACKGROUND)+.05)/(_luminance(value)+.05) >= 4.5)


def font_pixels(size, options):
    return max(1, round(size*options.text_scale/100))


def _gray(value):
    r,g,b=_rgb(value)
    c=round(255*(.299*r+.587*g+.114*b))
    return f"#{c:02x}{c:02x}{c:02x}"


def ink(value, options):
    v=value.lower()
    if v in _TEXT_INKS and options.text_color.lower()!=DEFAULT_TEXT:
        value=options.text_color
    elif v in _ACCENT_INKS and options.accent_color.lower()!=DEFAULT_ACCENT:
        value=options.accent_color
    return _gray(value) if options.monochrome else value


def css_for(css, options):
    if options.text_scale != 100:
        css=_FONT_SIZE.sub(lambda m: m[1]+str(font_pixels(float(m[2]),options))+"px",css)
    if options.font_family != "sans-serif":
        css=_FAMILY.sub(lambda m:m[1]+options.font_family,css)
    return _COLOR.sub(lambda m:ink(m[0],options),css)


def html_for(html, options):
    """Style only generated markup. A user filename or tool ID is not CSS."""
    def tag(m):
        result=_STYLE.sub(lambda a:a[1]+css_for(a[2],options)+a[3],m[0])
        return _BG.sub(lambda a:a[1]+ink(a[2],options)+a[3],result)
    return _TAG.sub(tag,html)


def image_for(image, gui, options):
    """Convert on white paper rather than dropping transparent icon backgrounds."""
    if not options.monochrome:
        return image
    if image.hasAlphaChannel():
        flat=gui.QImage(image.width(),image.height(),gui.QImage.Format_RGB32)
        flat.fill(gui.QColor("white"))
        painter=gui.QPainter(flat)
        try:
            painter.drawImage(0,0,image)
        finally:
            painter.end()
        image=flat
    return image.convertToFormat(gui.QImage.Format_Grayscale8)


def page_bands(options):
    return font_pixels(36,options),font_pixels(30,options)
