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
    for path in (build_start(), build_help(), build_ping(), build_lounge()):
        print(path)
