"""
Icone al tratto di Datarium, disegnate qui (niente emoji ne' file PNG): stesso spessore ovunque,
nitide a ogni dimensione, con il colore giusto in tema chiaro e scuro.

    ctk.CTkButton(..., text="Scegli", image=ui_icons.icon("folder"))
    ctk.CTkButton(..., text="Avvia", image=ui_icons.icon("copy", color=brand.ON_ACCENT))
"""
import functools

import customtkinter as ctk
from PIL import Image, ImageColor, ImageDraw

import brand

_GRID, _K = 24, 16              # disegno su griglia 24x24, ingrandita e poi ridotta

# l = linea spezzata, r = rettangolo arrotondato (x0,y0,x1,y1,raggio), c = cerchio (cx,cy,r),
# a = arco (cx,cy,r,inizio,fine), d = punto pieno (cx,cy,r)
_SHAPES = {
    "home": [("l", 4, 11, 12, 4, 20, 11), ("l", 6, 10, 6, 20, 18, 20, 18, 10), ("l", 10, 20, 10, 14, 14, 14, 14, 20)],
    "folder": [("l", 3, 18, 3, 5, 9, 5, 11, 8, 21, 8, 21, 19, 3, 19, 3, 18)],
    "file": [("l", 6, 3, 14, 3, 19, 8, 19, 21, 6, 21, 6, 3), ("l", 14, 3, 14, 8, 19, 8)],
    "album": [("r", 3, 3, 10, 10, 1.5), ("r", 14, 3, 21, 10, 1.5), ("r", 3, 14, 10, 21, 1.5), ("r", 14, 14, 21, 21, 1.5)],
    "photos": [("r", 3, 4, 21, 20, 2.5), ("c", 8.5, 9.5, 1.6), ("l", 4, 18, 10, 13, 13, 15.5, 17, 11, 20.5, 15)],
    "people": [("c", 9, 8, 3.5), ("a", 9, 20, 6.5, 180, 360), ("a", 16.5, 8, 3, 270, 90), ("a", 16, 20, 5.8, 290, 360)],
    "copy": [("r", 3, 3, 14, 14, 2), ("l", 18, 9, 21, 9, 21, 21, 9, 21, 9, 18), ("l", 8.5, 6, 8.5, 11), ("l", 6, 8.5, 11, 8.5)],
    "sync": [("l", 4, 8, 20, 8), ("l", 16, 4, 20, 8, 16, 12), ("l", 20, 16, 4, 16), ("l", 8, 12, 4, 16, 8, 20)],
    "verify": [("l", 12, 3, 20, 6, 20, 12, 17, 17.5, 12, 21, 7, 17.5, 4, 12, 4, 6, 12, 3), ("l", 8.5, 12, 11, 14.5, 15.5, 9.5)],
    "settings": [("l", 4, 7, 20, 7), ("l", 4, 17, 20, 17), ("d", 9, 7, 2.8), ("d", 15, 17, 2.8)],
    "plus": [("l", 12, 5, 12, 19), ("l", 5, 12, 19, 12)],
    "close": [("l", 6, 6, 18, 18), ("l", 18, 6, 6, 18)],
    "undo": [("l", 8, 4, 4, 8, 8, 12), ("l", 4, 8, 14, 8), ("a", 14, 13.5, 5.5, 270, 90), ("l", 14, 19, 8, 19)],
    "open": [("l", 9, 5, 16, 12, 9, 19)],
    "down": [("l", 5, 9, 12, 16, 19, 9)],
}


def _draw(name, color, px):
    side = _GRID * _K
    im = Image.new("RGBA", (side, side), ImageColor.getrgb(color)[:3] + (0,))
    d = ImageDraw.Draw(im)
    w, half = round(1.8 * _K), 0.9 * _K

    def dot(x, y):
        d.ellipse((x - half, y - half, x + half, y + half), fill=color)
    for kind, *v in _SHAPES[name]:
        v = [n * _K for n in v] if kind != "a" else [n * _K for n in v[:3]] + v[3:]
        if kind == "l":
            pts = list(zip(v[::2], v[1::2]))
            d.line(pts, fill=color, width=w)
            for p in pts:
                dot(*p)             # estremi e giunzioni arrotondati
        elif kind == "r":
            d.rounded_rectangle((v[0] - half, v[1] - half, v[2] + half, v[3] + half), v[4] + half, outline=color, width=w)
        elif kind == "a":
            d.arc((v[0] - v[2] - half, v[1] - v[2] - half, v[0] + v[2] + half, v[1] + v[2] + half), v[3], v[4], fill=color, width=w)
        else:
            r = v[2] + half
            box = (v[0] - r, v[1] - r, v[0] + r, v[1] + r)
            d.ellipse(box, fill=color) if kind == "d" else d.ellipse(box, outline=color, width=w)
    return im.resize((px, px), Image.LANCZOS)


@functools.lru_cache(maxsize=None)
def icon(name, size=18, color=brand.TEXT):
    """CTkImage dell'icona; color e' una coppia (tema chiaro, tema scuro)."""
    return ctk.CTkImage(light_image=_draw(name, color[0], size * 3), dark_image=_draw(name, color[1], size * 3), size=(size, size))
