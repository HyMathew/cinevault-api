"""Render the API flagship preview as a deterministic architecture composition.

Usage: python build-banner.py --fonts /path/to/fonts
Requires Pillow; font files Georgia, Georgia italic, Arial and Consolas.
"""

from argparse import ArgumentParser
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
parser = ArgumentParser(description=__doc__)
parser.add_argument("--fonts", type=Path, required=True)
args = parser.parse_args()

INK, PAPER, LAVENDER, MUTE = "#100d18", "#f6f1ff", "#cab7ff", "#b5abc6"
canvas = Image.new("RGB", (1280, 640), INK)
draw = ImageDraw.Draw(canvas)


def font(name, size):
    return ImageFont.truetype(str(args.fonts / name), size)


def write(x, y, value, name, size, color=PAPER):
    draw.text((x, y), value, font=font(name, size), fill=color)


draw.polygon([(0, 180), (1280, 80), (1280, 640), (0, 430)], fill="#1c152a")
draw.line((42, 100, 1238, 100), fill="#504664", width=1)
draw.polygon([(44, 40), (86, 40), (78, 63), (36, 63)], outline=LAVENDER, width=2)
draw.line((70, 45, 66, 58), fill=LAVENDER, width=2)
write(102, 29, "CineVault", "georgiai.ttf", 35)
write(1000, 43, "RT0705 / API", "consola.ttf", 19, LAVENDER)

write(50, 137, "API", "georgiai.ttf", 105)
write(55, 252, "Le tiers métier", "georgia.ttf", 38)
draw.line((53, 324, 367, 324), fill=LAVENDER, width=2)
write(54, 352, "Contrats REST.", "arialbd.ttf", 28)
write(54, 393, "Intégrité des données.", "arialbd.ttf", 27)
write(54, 467, "Python / Flask", "consola.ttf", 23, LAVENDER)
write(54, 500, "JSON · MongoDB", "consola.ttf", 23, MUTE)
write(54, 550, "Architecture logique", "arial.ttf", 20, MUTE)


# Branching storage port: the API selects a single adapter at startup.
def box(x, y, width, height, title, subtitle, fill, border):
    draw.rounded_rectangle(
        (x, y, x + width, y + height), radius=12, fill=fill, outline=border, width=2
    )
    write(x + 22, y + 17, title, "arialbd.ttf", 26)
    write(x + 22, y + 54, subtitle, "consola.ttf", 18, MUTE)


def arrow(x1, y1, x2, y2):
    draw.line((x1, y1, x2, y2), fill=LAVENDER, width=3)
    draw.polygon([(x2, y2), (x2 - 12, y2 - 6), (x2 - 12, y2 + 6)], fill=LAVENDER)


box(433, 135, 252, 97, "Web", "HTTP / JSON", "#261e38", "#73658c")
arrow(685, 184, 721, 184)
box(721, 135, 510, 97, "API REST", "validation · RBAC · transactions", "#3a2d54", LAVENDER)
draw.line((976, 232, 976, 244), fill=LAVENDER, width=3)
draw.line((976, 275, 976, 284), fill=LAVENDER, width=3)
draw.line((622, 284, 1042, 284), fill=LAVENDER, width=3)
draw.line((622, 284, 622, 311), fill=LAVENDER, width=3)
draw.polygon([(615, 300), (629, 300), (622, 312)], fill=LAVENDER)
draw.line((1042, 284, 1042, 311), fill=LAVENDER, width=3)
draw.polygon([(1035, 300), (1049, 300), (1042, 312)], fill=LAVENDER)
write(670, 252, "Persistance Enterprise · choix exclusif", "consola.ttf", 17, LAVENDER)
box(433, 312, 378, 112, "JSON v2", "document transactionnel", "#261e38", "#73658c")
box(852, 312, 379, 112, "MongoDB", "transactions / TLS", "#261e38", "#73658c")
draw.rectangle((433, 470, 1231, 567), fill="#16111f", outline="#66557f")
write(456, 485, "GET /health", "consola.ttf", 22, LAVENDER)
write(456, 525, "200  {" + '"status": "ok"' + "}", "consola.ttf", 23)
write(1000, 514, "PROFIL RT0705", "consola.ttf", 16, MUTE)
draw.line((433, 613, 1232, 613), fill="#675578", width=1)
write(433, 620, "FLUX LOGIQUES  /  UN SEUL MOTEUR PAR INSTANCE", "consola.ttf", 14, MUTE)
canvas.save(HERE / "banner.png", optimize=True)
