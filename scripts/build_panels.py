"""Generate crisp SANA X MUSIC panel artwork locally (2x supersampled Pillow)."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
S = 2  # supersampling factor
W, H = 1280 * S, 720 * S

BG = '#0f0e14'
PANEL = '#15121e'
BORDER = '#353146'
LAVENDER = '#c8b6f0'
LAVENDER_DARK = '#6f5fa8'
LIME = '#e5efac'
IVORY = '#f7f4ec'
MUTED = '#9b98a8'


def sc(v):
    return int(round(v * S))


def font(size, bold=False):
    return ImageFont.truetype(
        str(ROOT / 'assets' / ('Montserrat-Bold.ttf' if bold else 'Montserrat-Regular.ttf')),
        sc(size),
    )


def new_canvas():
    image = Image.new('RGB', (W, H), BG)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((sc(28), sc(28), W - sc(28), H - sc(28)), radius=sc(28), fill=PANEL, outline=BORDER, width=sc(2))
    draw.text((sc(76), sc(66)), 'S A N A   X   M U S I C   /   V C   A T E L I E R', font=font(17, True), fill=LAVENDER)
    draw.line((sc(76), sc(116), W - sc(76), sc(116)), fill=BORDER, width=sc(2))
    draw.text((sc(76), sc(646)), 'PRIVATE TELEGRAM VOICE PLAYER', font=font(13), fill=MUTED)
    tag = 'SANA X MUSIC'
    face = font(14, True)
    draw.text((W - sc(76) - face.getlength(tag), sc(644)), tag, font=face, fill=LIME)
    return image, draw


def pill(draw, x, y, text, fill=LIME, fg=BG, size=18, pad_x=22, pad_y=10, outline=None):
    face = font(size, True)
    tw = face.getlength(text)
    w = tw + sc(pad_x * 2)
    h = sc(size * 1.35 + pad_y * 2)
    draw.rounded_rectangle((sc(x), sc(y), sc(x) + w, sc(y) + h), radius=h // 2, fill=fill, outline=outline or fill, width=sc(2))
    draw.text((sc(x + pad_x), sc(y) + (h / S - size * 1.35) / 2 - sc(1)), text, font=face, fill=fg)
    return w / S, h / S


def star(draw, cx, cy, r, fill=LIME):
    cx, cy, r = sc(cx), sc(cy), sc(r)
    inner = int(r * 0.28)
    pts = [(cx, cy - r), (cx + inner, cy - inner), (cx + r, cy), (cx + inner, cy + inner),
           (cx, cy + r), (cx - inner, cy + inner), (cx - r, cy), (cx - inner, cy - inner)]
    draw.polygon(pts, fill=fill)


def note(draw, x, y, scale=1.0, color=LAVENDER):
    # Eighth-note pair drawn with crisp ellipses and stems.
    r = sc(11 * scale)
    x, y = sc(x), sc(y)
    draw.ellipse((x - r, y - int(r * 0.7), x + r, y + int(r * 0.7)), fill=color)
    dx = sc(42 * scale)
    draw.ellipse((x + dx - r, y + sc(12 * scale) - int(r * 0.7), x + dx + r, y + sc(12 * scale) + int(r * 0.7)), fill=color)
    sw = max(sc(3 * scale), 2)
    top = y - sc(62 * scale)
    draw.line((x + r - sw // 2, y, x + r - sw // 2, top), fill=color, width=sw)
    draw.line((x + dx + r - sw // 2, y + sc(12 * scale), x + dx + r - sw // 2, top + sc(12 * scale)), fill=color, width=sw)
    draw.polygon([(x + r - sw // 2, top), (x + dx + r, top + sc(12 * scale)),
                  (x + dx + r, top + sc(24 * scale)), (x + r - sw // 2, top + sc(12 * scale))], fill=color)


def vinyl(draw, cx, cy, radius):
    cx, cy, radius = sc(cx), sc(cy), sc(radius)
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill='#0b0a10', outline=LAVENDER_DARK, width=sc(3))
    for frac in (0.92, 0.82, 0.72, 0.62):
        r = int(radius * frac)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline='#2b2540', width=sc(2))
    # Highlight arc
    r = int(radius * 0.88)
    draw.arc((cx - r, cy - r, cx + r, cy + r), start=205, end=265, fill=LAVENDER, width=sc(4))
    lr = int(radius * 0.36)
    draw.ellipse((cx - lr, cy - lr, cx + lr, cy + lr), fill=LAVENDER)
    pr = int(radius * 0.13)
    draw.polygon([(cx - pr // 2, cy - pr), (cx + pr, cy), (cx - pr // 2, cy + pr)], fill=BG)


def finish(image, name):
    out = image.resize((1280, 720), Image.Resampling.LANCZOS)
    target = ROOT / 'assets' / name
    if target.suffix == '.png':
        out.save(target, optimize=True)
    else:
        out.save(target, quality=92, optimize=True)
    return target


def build_start():
    image, draw = new_canvas()
    pill(draw, 76, 152, '/START')
    draw.text((sc(72), sc(228)), 'WELCOME TO', font=font(62, True), fill=IVORY)
    draw.text((sc(72), sc(306)), 'SANA X', font=font(88, True), fill=LAVENDER)
    draw.text((sc(72), sc(404)), 'MUSIC', font=font(88, True), fill=LIME)
    draw.rounded_rectangle((sc(76), sc(512), sc(620), sc(522)), radius=sc(5), fill=LAVENDER_DARK)
    draw.text((sc(76), sc(544)), 'Your vibe. Your music. Your moment.', font=font(24), fill=MUTED)
    vinyl(draw, 960, 362, 192)
    star(draw, 1160, 175, 22, LIME)
    star(draw, 780, 545, 14, LAVENDER)
    note(draw, 760, 205, 0.85, LAVENDER)
    note(draw, 1150, 495, 0.75, LIME)
    pill(draw, 880, 568, 'PRESS PLAY', fill=LIME, fg=BG, size=15, pad_x=18, pad_y=8)
    return finish(image, 'sana-start.png')


def build_help():
    image, draw = new_canvas()
    pill(draw, 76, 152, '/HELP')
    draw.text((sc(72), sc(232)), 'HELP MENU', font=font(86, True), fill=IVORY)
    draw.rounded_rectangle((sc(76), sc(338), sc(650), sc(348)), radius=sc(5), fill=LAVENDER)
    draw.text((sc(76), sc(372)), 'Every command. One place.', font=font(26), fill=MUTED)
    x = 76
    for label in ('PLAY', 'QUEUE', 'CONTROLS'):
        w, _ = pill(draw, x, 510, label, fill='#211c30', fg=LIME, size=16, pad_x=22, pad_y=10, outline=LAVENDER_DARK)
        x += w + 16
    # Stacked command cards on the right
    cards = [('/play  song name', 'play', LAVENDER), ('/queue  /skip', 'list', LIME), ('/pause  /stop', 'pause', LAVENDER)]
    for i, (label, icon, accent) in enumerate(cards):
        y = 205 + i * 125
        draw.rounded_rectangle((sc(770), sc(y), sc(1170), sc(y + 100)), radius=sc(20), fill='#1e1930', outline=LAVENDER_DARK, width=sc(2))
        draw.ellipse((sc(792), sc(y + 22), sc(848), sc(y + 78)), fill=accent)
        cy = y + 50
        if icon == 'play':
            draw.polygon([(sc(813), sc(cy - 11)), (sc(831), sc(cy)), (sc(813), sc(cy + 11))], fill=BG)
        elif icon == 'list':
            for dy in (-9, 0, 9):
                draw.ellipse((sc(808), sc(cy + dy - 2), sc(812), sc(cy + dy + 2)), fill=BG)
                draw.line((sc(817), sc(cy + dy), sc(832), sc(cy + dy)), fill=BG, width=sc(3))
        elif icon == 'pause':
            draw.rounded_rectangle((sc(810), sc(cy - 11), sc(816), sc(cy + 11)), radius=sc(2), fill=BG)
            draw.rounded_rectangle((sc(824), sc(cy - 11), sc(830), sc(cy + 11)), radius=sc(2), fill=BG)
        draw.text((sc(872), sc(y + 35)), label, font=font(20, True), fill=IVORY)
    draw.ellipse((sc(1090), sc(150), sc(1180), sc(240)), fill=LIME)
    qf = font(48, True)
    draw.text((sc(1135) - qf.getlength('?') / 2, sc(164)), '?', font=qf, fill=BG)
    star(draw, 750, 165, 18, LIME)
    star(draw, 1180, 585, 16, LAVENDER)
    return finish(image, 'sana-help.png')


def build_ping():
    image, draw = new_canvas()
    pill(draw, 76, 152, '/PING')
    draw.text((sc(72), sc(232)), 'PONG!', font=font(118, True), fill=IVORY)
    draw.rounded_rectangle((sc(76), sc(382), sc(610), sc(392)), radius=sc(5), fill=LAVENDER)
    draw.text((sc(76), sc(420)), 'Loud and clear.', font=font(30, True), fill=LAVENDER)
    draw.text((sc(76), sc(472)), 'SANA X MUSIC is online and ready.', font=font(22), fill=MUTED)
    # Equalizer bars on the right
    heights = [70, 130, 200, 260, 180, 230, 150, 95, 55]
    base_y = 500
    for i, h in enumerate(heights):
        x = 780 + i * 44
        color = LIME if i % 3 == 1 else LAVENDER
        draw.rounded_rectangle((sc(x), sc(base_y - h), sc(x + 22), sc(base_y)), radius=sc(11), fill=color)
    pill(draw, 960, 160, "I'M ONLINE", fill=LIME, fg=BG, size=16, pad_x=20, pad_y=10)
    star(draw, 790, 200, 20, LIME)
    star(draw, 1170, 545, 14, LAVENDER)
    return finish(image, 'sana-ping.png')


def build_lounge():
    image, draw = new_canvas()
    draw.text((sc(76), sc(195)), 'SANA X', font=font(88, True), fill=IVORY)
    draw.text((sc(76), sc(298)), 'MUSIC', font=font(88, True), fill=LAVENDER)
    draw.text((sc(80), sc(425)), 'Your people. Your music. Your moment.', font=font(23), fill=MUTED)
    draw.line((sc(80), sc(505), sc(640), sc(505)), fill=BORDER, width=sc(2))
    draw.text((sc(80), sc(534)), 'PRESS PLAY. STAY A WHILE.', font=font(17, True), fill=LIME)
    vinyl(draw, 1000, 365, 190)
    star(draw, 820, 180, 18, LIME)
    return finish(image, 'lounge.jpg')


if __name__ == '__main__':
    for build in (build_start, build_help, build_ping, build_lounge,
                  build_now_playing, build_queue, build_voicecheck, build_owner):
        print(build())


# ── Refreshed panels ────────────────────────────────────────────────────
# The originals were flat text on a card. These add a consistent visual
# grammar: a status pill that says what the panel is for, a real hierarchy,
# and the same vinyl/equalizer motifs so every screen feels like one product.

def glow(draw, cx, cy, radius, color, steps=26):
    """Soft radial glow, drawn as shrinking translucent discs.

    Pillow has no gradient brush, so the falloff is approximated by stacking
    increasingly opaque discs. Cheap, and it reads as light rather than a
    solid circle at thumbnail size.
    """
    cx, cy, radius = sc(cx), sc(cy), sc(radius)
    for step in range(steps, 0, -1):
        frac = step / steps
        r = int(radius * frac)
        alpha = int(26 * (1 - frac) ** 2) + 2
        overlay = Image.new('RGBA', (r * 2, r * 2), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        rgb = tuple(int(color.lstrip('#')[i:i + 2], 16) for i in (0, 2, 4))
        odraw.ellipse((0, 0, r * 2, r * 2), fill=rgb + (alpha,))
        draw._image.paste(overlay, (cx - r, cy - r), overlay)


def status_pill(draw, x, y, text, accent=LIME):
    """Small dot + label: the 'what am I looking at' marker."""
    face = font(15, True)
    tw = face.getlength(text)
    w = tw + sc(64)
    h = sc(46)
    draw.rounded_rectangle((sc(x), sc(y), sc(x) + w, sc(y) + h),
                           radius=h // 2, fill='#1d1830',
                           outline=accent, width=sc(2))
    dot = sc(7)
    cy = sc(y) + h // 2
    draw.ellipse((sc(x) + sc(22) - dot, cy - dot,
                  sc(x) + sc(22) + dot, cy + dot), fill=accent)
    draw.text((sc(x) + sc(42), sc(y) + h / 2 / S - 11), text, font=face, fill=accent)
    return w / S


def divider(draw, x, y, width, color=BORDER):
    draw.line((sc(x), sc(y), sc(x + width), sc(y)), fill=color, width=sc(2))


def build_now_playing():
    """The card shown with every track: title slot, played-progress motif."""
    image, draw = new_canvas()
    draw._image = image
    glow(draw, 980, 360, 300, LAVENDER_DARK)

    status_pill(draw, 76, 152, 'NOW PLAYING', LIME)
    draw.text((sc(72), sc(226)), 'NOW', font=font(66, True), fill=IVORY)
    draw.text((sc(72), sc(300)), 'PLAYING', font=font(66, True), fill=LAVENDER)

    # Where the track title goes on the real card. Drawn as a placeholder
    # because the image is cached per-decorative-slot, not per song.
    draw.rounded_rectangle((sc(76), sc(404), sc(600), sc(430)),
                           radius=sc(13), fill='#241d38')
    draw.rounded_rectangle((sc(76), sc(404), sc(392), sc(430)),
                           radius=sc(13), fill=LIME)
    draw.text((sc(76), sc(452)), 'SANA X MUSIC  ·  HIGH QUALITY AUDIO',
              font=font(17), fill=MUTED)

    vinyl(draw, 980, 330, 176)
    # Playing-state bars under the record.
    heights = [26, 42, 62, 88, 62, 44, 30, 20]
    for i, h in enumerate(heights):
        x = 812 + i * 44
        color = LIME if i % 2 == 0 else LAVENDER
        draw.rounded_rectangle((sc(x), sc(560 - h), sc(x + 18), sc(560)),
                              radius=sc(9), fill=color)
    pill(draw, 856, 596, 'STREAMING', fill='#211c30', fg=LIME, size=14,
         pad_x=20, pad_y=8, outline=LAVENDER_DARK)
    star(draw, 1190, 180, 20, LIME)
    star(draw, 760, 470, 12, LAVENDER)
    note(draw, 776, 168, 0.7, LAVENDER)
    return finish(image, 'sana-playing.png')


def build_queue():
    """Queue view: numbered rows, matching the /queue card layout."""
    image, draw = new_canvas()
    draw._image = image
    glow(draw, 1060, 250, 240, LAVENDER_DARK)

    status_pill(draw, 76, 152, 'QUEUE', LAVENDER)
    draw.text((sc(72), sc(228)), 'UP NEXT', font=font(80, True), fill=IVORY)
    draw.text((sc(76), sc(330)), 'Curate the room, one track at a time.',
              font=font(23), fill=MUTED)
    divider(draw, 76, 386, 560)

    rows = [('01', 'PLAYING NOW', LIME), ('02', 'UP NEXT', LAVENDER),
            ('03', 'QUEUED', MUTED), ('04', 'QUEUED', MUTED)]
    for i, (number, label, accent) in enumerate(rows):
        y = 414 + i * 60
        draw.text((sc(78), sc(y)), number, font=font(19, True), fill=accent)
        draw.rounded_rectangle((sc(130), sc(y + 4), sc(150), sc(y + 8)),
                               radius=sc(2), fill=accent)
        draw.text((sc(166), sc(y)), label, font=font(17, True),
                  fill=IVORY if i < 2 else MUTED)
        if i < 2:
            draw.rounded_rectangle((sc(430), sc(y + 4), sc(560), sc(y + 10)),
                                   radius=sc(3), fill='#2b2540')

    # Big number motif on the right.
    big = font(190, True)
    draw.text((sc(1000) - big.getlength('04') / 2, sc(300)), '04',
              font=big, fill='#1c1730')
    equalizer_small(draw, 1010, 560, accent=LIME)
    star(draw, 1188, 168, 18, LIME)
    return finish(image, 'sana-queue.png')


def equalizer_small(draw, cx, base_y, accent=LIME, count=7):
    heights = [18, 30, 44, 58, 40, 26, 16][:count]
    total = count * 26
    for i, h in enumerate(heights):
        x = cx - total / 2 + i * 26
        color = accent if i % 2 == 0 else LAVENDER
        draw.rounded_rectangle((sc(x), sc(base_y - h), sc(x + 12), sc(base_y)),
                               radius=sc(6), fill=color)


def build_voicecheck():
    """Setup screen: the three checkmarks a room needs before audio plays."""
    image, draw = new_canvas()
    draw._image = image
    glow(draw, 940, 380, 280, LIME)

    status_pill(draw, 76, 152, 'SETUP CHECK', LIME)
    draw.text((sc(72), sc(228)), 'VOICE', font=font(80, True), fill=IVORY)
    draw.text((sc(72), sc(314)), 'CHECK', font=font(80, True), fill=LIME)
    draw.text((sc(76), sc(412)), 'Three things make a room play.',
              font=font(21), fill=MUTED)

    checks = [('ADMIN RIGHTS', LAVENDER), ('ASSISTANT PRESENT', LIME),
              ('VOICE CHAT OPEN', LAVENDER)]
    for i, (label, accent) in enumerate(checks):
        y = 470 + i * 62
        draw.ellipse((sc(80), sc(y), sc(120), sc(y + 40)), fill='#211c30',
                     outline=accent, width=sc(2))
        draw.line((sc(90), sc(y + 20), sc(97), sc(y + 28)), fill=accent, width=sc(4))
        draw.line((sc(97), sc(y + 28), sc(111), sc(y + 12)), fill=accent, width=sc(4))
        draw.text((sc(140), sc(y + 8)), label, font=font(18, True), fill=IVORY)

    # Shield motif.
    shield = [(1000, 190), (1120, 232), (1120, 350), (1000, 452), (880, 350), (880, 232)]
    draw.polygon([(sc(x), sc(y)) for x, y in shield], fill='#1a1528',
                 outline=LAVENDER_DARK)
    draw.polygon([(sc(x), sc(y)) for x, y in
                  [(1000, 232), (1092, 264), (1092, 348), (1000, 420),
                   (908, 348), (908, 264)]], outline=LIME, width=sc(3))
    draw.line((sc(950), sc(330), sc(985), sc(368)), fill=LIME, width=sc(9))
    draw.line((sc(985), sc(368), sc(1056), sc(280)), fill=LIME, width=sc(9))
    star(draw, 1190, 520, 16, LIME)
    return finish(image, 'sana-voicecheck.png')


def build_owner():
    """Owner desk: the panel behind /stats, /logs and broadcasts."""
    image, draw = new_canvas()
    draw._image = image
    glow(draw, 1000, 300, 260, LIME)

    status_pill(draw, 76, 152, 'OWNER DESK', LIME)
    draw.text((sc(72), sc(228)), 'THE', font=font(74, True), fill=IVORY)
    draw.text((sc(72), sc(308)), 'OBSERVATORY', font=font(74, True), fill=LIME)
    draw.text((sc(76), sc(410)), 'Everything running. In one place.',
              font=font(22), fill=MUTED)

    stats = [('UPTIME', LAVENDER), ('GROUPS', LIME), ('PLAYS', LAVENDER)]
    for i, (label, accent) in enumerate(stats):
        x = 76 + i * 182
        draw.rounded_rectangle((sc(x), sc(470), sc(x + 158), sc(566)),
                               radius=sc(18), fill='#1c1730', outline=BORDER,
                               width=sc(2))
        draw.rounded_rectangle((sc(x + 18), sc(492), sc(x + 96), sc(500)),
                               radius=sc(4), fill=accent)
        draw.rounded_rectangle((sc(x + 18), sc(516), sc(x + 132), sc(524)),
                               radius=sc(4), fill='#2b2540')
        draw.text((sc(x + 18), sc(538)), label, font=font(13, True), fill=accent)

    # Crown motif.
    crown = [(880, 400), (940, 300), (1000, 380), (1060, 300), (1120, 400),
             (1120, 452), (880, 452)]
    draw.polygon([(sc(x), sc(y)) for x, y in crown], fill=LIME)
    draw.rounded_rectangle((sc(884), sc(462), sc(1116), sc(478)),
                           radius=sc(8), fill=LAVENDER)
    for cx in (940, 1000, 1060):
        draw.ellipse((sc(cx - 9), sc(286), sc(cx + 9), sc(304)), fill=LAVENDER)
    star(draw, 1180, 200, 18, LIME)
    return finish(image, 'sana-owner.png')
