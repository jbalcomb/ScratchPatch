"""Made-up phone screen recordings for the screens tests: a Spotify-like dark playlist scrolled by a thumb.

Needs Pillow and ffmpeg (tests that use it skip without them). Every title and artist is invented.
"""

import random
import subprocess

W, H = 1080, 2400
ROW = 176
TOP = 900          # where the first row starts in the content, below the header
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

WORDS = ("Amber Neon Velvet Harbor Midnight Static Golden River Paper Echo Lantern Silver Hollow Signal "
         "Copper Morning Glass Thunder Quiet Ember Cobalt Driftwood Satellite Juniper Orchid Canyon "
         "Falcon Marble Prairie Winter Saffron Atlas Meridian Willow Granite Comet Tidal Ivory Harvest").split()


def tracks(n, seed=7):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        title = " ".join(rng.sample(WORDS, rng.choice([1, 2, 2, 3])))
        artists = [" ".join(rng.sample(WORDS, 2)) + rng.choice(["", "s", " Band", " Trio"])
                   for _ in range(rng.choice([1, 1, 1, 2]))]
        out.append({"title": title, "artists": artists, "explicit": rng.random() < 0.25})
    return out


def content_image(items, recommended):
    from PIL import Image, ImageDraw, ImageFont
    title_font, sub_font = ImageFont.truetype(FONT, 44), ImageFont.truetype(FONT, 36)
    big = ImageFont.truetype(BOLD, 84)
    height = TOP + ROW * (len(items) + len(recommended)) + 400 + H
    img = Image.new("RGB", (W, height), (18, 18, 18))
    d = ImageDraw.Draw(img)
    d.rectangle((290, 180, 790, 680), fill=(90, 60, 120))
    d.text((44, 720), "Road Trip Mix", font=big, fill=(255, 255, 255))
    d.text((44, 830), "James · 42 songs, 2 hr 31 min", font=sub_font, fill=(179, 179, 179))
    y = TOP
    rng = random.Random(3)

    def row(item, y):
        shade = rng.randrange(40, 140)
        d.rectangle((44, y + 18, 184, y + 158), fill=(shade, shade // 2, 200 - shade))
        d.text((220, y + 30), item["title"], font=title_font, fill=(255, 255, 255))
        x = 220
        if item["explicit"]:
            d.rectangle((x, y + 100, x + 34, y + 134), fill=(179, 179, 179))
            d.text((x + 8, y + 98), "E", font=ImageFont.truetype(FONT, 28), fill=(18, 18, 18))
            x += 48
        d.text((x, y + 96), ", ".join(item["artists"]), font=sub_font, fill=(179, 179, 179))
        d.text((1000, y + 60), "⋮", font=title_font, fill=(179, 179, 179))

    for item in items:
        row(item, y)
        y += ROW
    y += 80
    d.text((44, y), "Recommended", font=ImageFont.truetype(BOLD, 56), fill=(255, 255, 255))
    d.text((44, y + 80), "Based on what's in this playlist", font=sub_font, fill=(179, 179, 179))
    y += 200
    for item in recommended:
        row(item, y)
        y += ROW
    return img


def overlay(frame):
    from PIL import ImageDraw, ImageFont
    d = ImageDraw.Draw(frame)
    d.rectangle((0, 0, W, 100), fill=(18, 18, 18))
    d.text((60, 30), "9:41", font=ImageFont.truetype(FONT, 36), fill=(255, 255, 255))
    d.rectangle((16, 1960, W - 16, 2100), fill=(70, 40, 50))
    d.text((150, 1975), "Currently Playing Song", font=ImageFont.truetype(FONT, 38), fill=(255, 255, 255))
    d.text((150, 2030), "Someone Else", font=ImageFont.truetype(FONT, 32), fill=(200, 200, 200))
    d.rectangle((0, 2120, W, H), fill=(10, 10, 10))
    for i, label in enumerate(["Home", "Search", "Your Library", "Create"]):
        d.text((60 + i * 260, 2230), label, font=ImageFont.truetype(FONT, 30), fill=(179, 179, 179))


def scroll_offsets(total, fps=30, speed=700, seed=1):
    """A thumb: swipes of varying speed with short pauses, until `total` pixels are scrolled."""
    rng = random.Random(seed)
    offsets, y = [0.0] * fps, 0.0  # one second still at the start
    while y < total:
        v = speed * rng.uniform(0.6, 1.4)
        for _ in range(int(fps * rng.uniform(0.6, 1.2))):
            y = min(total, y + v / fps)
            offsets.append(y)
        offsets.extend([y] * int(fps * rng.uniform(0.1, 0.5)))
    offsets.extend([y] * fps)
    return offsets


def make_video(path, items, recommended=(), fps=30, speed=700, seed=1):
    content = content_image(items, list(recommended))
    total = TOP + ROW * len(items) + 500 - 1100
    command = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
               "-r", str(fps), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "veryfast",
               str(path)]
    process = subprocess.Popen(command, stdin=subprocess.PIPE)
    for y in scroll_offsets(total, fps, speed, seed):
        frame = content.crop((0, int(y), W, int(y) + H))
        overlay(frame)
        process.stdin.write(frame.tobytes())
    process.stdin.close()
    if process.wait() != 0:
        raise RuntimeError("ffmpeg failed")
    return path
