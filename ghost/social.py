"""Share images.

A link with no image is a grey box in Messenger, WhatsApp and Facebook, which is
exactly where pool players pass things around. The image is most of what decides
whether anyone clicks, so it is worth more than its weight suggests.

Drawn rather than photographed: we have no rights to any player's likeness, and
a rating is a number anyway.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

# Facebook and X both want 1200x630. Anything else gets cropped unpredictably.
SIZE = (1200, 630)

INK = (8, 20, 23)
CLOTH = (17, 48, 57)
CHALK = (98, 180, 206)
IVORY = (233, 230, 221)
MUTED = (125, 148, 156)
GOLD = (215, 162, 63)


def _font(size: int, bold: bool = False):
    """A real font if the system has one, otherwise Pillow's built-in.

    Never raises: a missing font must degrade to an ugly image, not to no image.
    """
    candidates = (
        ["arialbd.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf", "Verdana Bold.ttf"]
        if bold else
        ["arial.ttf", "Arial.ttf", "DejaVuSans.ttf", "Verdana.ttf"]
    )
    for name in candidates:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _diamonds(draw: ImageDraw.ImageDraw, y: int, count: int = 9) -> None:
    """The sights inlaid along a table rail."""
    gap = SIZE[0] // (count + 1)
    for i in range(1, count + 1):
        x, r = gap * i, 6
        colour = CHALK if i == (count + 1) // 2 else CLOTH
        draw.polygon([(x, y - r), (x + r, y), (x, y + r), (x - r, y)], fill=colour)


def render(path: Path, *, headline: str, sub: str = "", stat: str = "",
           stat_label: str = "") -> Path:
    """One share image. Overwrites whatever is there."""
    img = Image.new("RGB", SIZE, INK)
    draw = ImageDraw.Draw(img)

    # The lit table in a dark room, as a soft wash rather than a gradient mesh.
    for i in range(220):
        alpha = int(16 * (1 - i / 220))
        if alpha <= 0:
            continue
        draw.ellipse([760 - i * 3, 40 - i * 2, 1240 + i * 3, 460 + i * 2],
                     outline=(INK[0] + alpha // 3, INK[1] + alpha // 2, INK[2] + alpha // 2))

    draw.rectangle([0, 0, SIZE[0], 6], fill=CLOTH)
    _diamonds(draw, 44)

    mark = _font(34, bold=True)
    draw.text((72, 86), "GHOST", font=mark, fill=IVORY)
    w = draw.textlength("GHOST", font=mark)
    draw.text((72 + w + 18, 92), "open pool ratings", font=_font(26), fill=MUTED)

    # Headline, wrapped by measurement rather than by guessing a character count.
    big = _font(78, bold=True)
    words, lines, line = headline.split(), [], ""
    for word in words:
        trial = f"{line} {word}".strip()
        if draw.textlength(trial, font=big) > 860 and line:
            lines.append(line)
            line = word
        else:
            line = trial
    if line:
        lines.append(line)
    lines = lines[:3]

    y = 200
    for ln in lines:
        draw.text((72, y), ln, font=big, fill=IVORY)
        y += 92

    if sub:
        draw.text((72, y + 14), sub[:78], font=_font(30), fill=MUTED)

    if stat:
        num = _font(132, bold=True)
        sw = draw.textlength(stat, font=num)
        draw.text((SIZE[0] - 96 - sw, 214), stat, font=num, fill=CHALK)
        if stat_label:
            lab = _font(26)
            lw = draw.textlength(stat_label.upper(), font=lab)
            draw.text((SIZE[0] - 96 - lw, 366), stat_label.upper(), font=lab, fill=MUTED)

    draw.rectangle([0, SIZE[1] - 5, SIZE[0], SIZE[1]], fill=GOLD)
    draw.text((72, SIZE[1] - 78), "ghostrating.com", font=_font(28), fill=MUTED)

    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)
    return path


def render_matchup(path: Path, *, a_name: str, a_rating: int, b_name: str,
                   b_rating: int, a_wins: int, b_wins: int, meetings: int,
                   fair: str, per_game: str) -> Path:
    """A head-to-head card, sized for a phone screen.

    The point is that it survives being screenshotted and posted somewhere with
    no caption: both names, both numbers, who leads, and the spot. Anything that
    needs explaining alongside it has failed.
    """
    img = Image.new("RGB", SIZE, INK)
    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, SIZE[0], 6], fill=CLOTH)
    _diamonds(draw, 44)

    mark = _font(28, bold=True)
    draw.text((72, 84), "GHOST", font=mark, fill=IVORY)
    w = draw.textlength("GHOST", font=mark)
    draw.text((72 + w + 16, 88), "ghostrating.com", font=_font(22), fill=MUTED)

    # Names, sized to fit rather than truncated - a cut-off surname looks broken.
    def fitted(text: str, limit: int, start: int = 54) -> ImageFont.FreeTypeFont:
        size = start
        while size > 26:
            f = _font(size, bold=True)
            if draw.textlength(text, font=f) <= limit:
                return f
            size -= 3
        return _font(26, bold=True)

    mid = SIZE[0] // 2
    draw.text((72, 176), a_name, font=fitted(a_name, 440), fill=IVORY)
    fb = fitted(b_name, 440)
    draw.text((SIZE[0] - 72 - draw.textlength(b_name, font=fb), 176), b_name,
              font=fb, fill=IVORY)

    num = _font(112, bold=True)
    draw.text((72, 244), str(a_rating), font=num, fill=CHALK)
    bw = draw.textlength(str(b_rating), font=num)
    draw.text((SIZE[0] - 72 - bw, 244), str(b_rating), font=num, fill=GOLD)

    vs = _font(30, bold=True)
    vw = draw.textlength("V", font=vs)
    draw.text((mid - vw / 2, 286), "V", font=vs, fill=MUTED)

    # The head-to-head record, which is the part nobody else publishes.
    rec = f"{a_wins}-{b_wins}"
    rf = _font(58, bold=True)
    rw = draw.textlength(rec, font=rf)
    draw.text((mid - rw / 2, 396), rec, font=rf, fill=IVORY)
    lab = f"in {meetings} meetings"
    lf = _font(24)
    lw = draw.textlength(lab, font=lf)
    draw.text((mid - lw / 2, 464), lab, font=lf, fill=MUTED)

    line = _font(30)
    for i, text in enumerate((per_game, f"Fair race: {fair}")):
        tw = draw.textlength(text, font=line)
        draw.text((mid - tw / 2, 512 + i * 40), text, font=line,
                  fill=IVORY if i else MUTED)

    draw.rectangle([0, SIZE[1] - 5, SIZE[0], SIZE[1]], fill=GOLD)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG", optimize=True)
    return path
