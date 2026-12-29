"""
Anteprima dell'Organizer: galleria di cartelle, ognuna con una pila di miniature. Aprendone una,
a sinistra resta l'elenco delle cartelle e a destra si vedono i file; un clic su un file lo
esclude o lo rimette.

Le miniature si preparano su un thread e arrivano alla finestra attraverso una coda letta dal
thread Tk: nessun widget viene toccato fuori dal thread principale. Si crea un solo widget per
file e al massimo PAGE per volta, cosi' anche le cartelle grandi si aprono subito.
"""
import collections
import os
import queue
import threading
import tkinter as tk

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont

import brand
import ergonomics as ergo
import folder_tidy

THUMB = 220                     # lato delle miniature in memoria (px)
TILE = 124                      # lato mostrato (unita' logiche)
CARD_W, CARD_H = 196, 118
PAGE = 48                       # file mostrati per volta
CACHE_MAX = 500
_SS = 2                         # sovracampionamento, per angoli morbidi

EMPTY_FILL = (57, 70, 92)
DOC_FILLS = [(74, 90, 107), (107, 90, 74), (79, 99, 83), (93, 80, 104)]
VISUAL_NAME = {"": "Cartella principale", "Da_Rivedere": "Da rivedere"}


def pretty(name):
    return VISUAL_NAME.get(name, name.replace("_", " "))


def files_label(n):
    return "1 file" if n == 1 else f"{n} file"


def _font(size):
    for name in ("segoeuib.ttf", "Arial Bold.ttf", "DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _rounded(im, radius):
    w, h = im.size
    mask = Image.new("L", (w * _SS, h * _SS), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w * _SS - 1, h * _SS - 1), radius * _SS, fill=255)
    out = im.convert("RGBA")
    out.putalpha(mask.resize((w, h), Image.LANCZOS))
    return out


def _crop(im, w, h):
    iw, ih = im.size
    k = max(w / iw, h / ih)
    im = im.resize((max(w, round(iw * k)), max(h, round(ih * k))), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def placeholder(path):
    """Riquadro con l'estensione, per i file senza immagine (o in attesa della miniatura)."""
    ext = os.path.splitext(path)[1].lstrip(".").upper()[:5] or "FILE"
    im = Image.new("RGB", (THUMB, THUMB), DOC_FILLS[sum(map(ord, ext)) % len(DOC_FILLS)])
    d = ImageDraw.Draw(im)
    f = _font(44)
    box = d.textbbox((0, 0), ext, font=f)
    d.text(((THUMB - box[2] - box[0]) / 2, (THUMB - box[3] - box[1]) / 2), ext, font=f, fill=(240, 240, 240))
    return im


def tile_image(im, included):
    im = _crop(im, TILE * 2, TILE * 2)
    if not included:
        im = Image.blend(im.convert("L").convert("RGB"), Image.new("RGB", im.size, (20, 24, 32)), 0.65)
    im = _rounded(im, 18)
    d = ImageDraw.Draw(im)
    s = im.width
    box = (s - 54, 14, s - 14, 54)
    if included:
        d.ellipse(box, fill=(255, 94, 30, 255))
        d.line([(s - 44, 35), (s - 37, 43), (s - 24, 26)], fill=(10, 10, 10, 255), width=5, joint="curve")
    else:
        d.ellipse(box, outline=(200, 205, 215, 255), width=4)
    return ctk.CTkImage(light_image=im, size=(TILE, TILE))


def pile_image(ims):
    """Una miniatura grande e due piccole a fianco; con meno file riempie lo spazio che c'e'."""
    w, h, gap = CARD_W * 2, CARD_H * 2, 6
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ims = ims[:3] or [Image.new("RGB", (8, 8), EMPTY_FILL)]
    if len(ims) == 1:
        boxes = [(0, 0, w, h)]
    elif len(ims) == 2:
        a = (w - gap) // 2
        boxes = [(0, 0, a, h), (a + gap, 0, w - a - gap, h)]
    else:
        a, b = round((w - gap) * 0.64), (h - gap) // 2
        boxes = [(0, 0, a, h), (a + gap, 0, w - a - gap, b), (a + gap, b + gap, w - a - gap, h - b - gap)]
    for im, (x, y, bw, bh) in zip(ims, boxes):
        out.paste(_rounded(_crop(im, bw, bh), 16), (x, y))
    return ctk.CTkImage(light_image=out, size=(CARD_W, CARD_H))


class PreviewGallery(ctk.CTkFrame):
    """thumb_fn(path) -> immagine PIL o None (chiamata sul thread di lavoro).
    on_change() viene chiamata sul thread Tk quando cambia quali file sono inclusi."""

    def __init__(self, master, thumb_fn, on_change=None):
        super().__init__(master, fg_color="transparent")
        self.thumb_fn, self.on_change = thumb_fn, on_change
        self.folders = {}                     # "Casa/Attrezzi" -> [elementi]
        self.current = None                   # None = galleria, altrimenti la cartella aperta
        self._cache = collections.OrderedDict()
        self._jobs, self._cond, self._done = collections.deque(), threading.Condition(), queue.Queue()
        self._waiting = collections.defaultdict(list)    # percorso -> funzioni da richiamare
        self._cards, self._columns, self._shown = [], 0, PAGE
        self._grid_box = self._view = None
        self._tile_w = 1
        self._closed = False
        threading.Thread(target=self._worker, daemon=True).start()
        self._poll()

    def destroy(self):
        self._closed = True
        with self._cond:
            self._jobs.clear()
            self._cond.notify_all()
        super().destroy()

    # ------------------------------------------------------------------ miniature
    def _worker(self):
        while True:
            with self._cond:
                while not self._jobs and not self._closed:
                    self._cond.wait()
                if self._closed:
                    return
                path = self._jobs.popleft()
            try:
                im = self.thumb_fn(path)
            except Exception:
                im = None
            self._done.put((path, im))

    def _poll(self):
        if self._closed:
            return
        for _ in range(8):                    # pochi per volta: la finestra resta fluida
            try:
                path, im = self._done.get_nowait()
            except queue.Empty:
                break
            self._cache[path] = im if im is not None else placeholder(path)
            while len(self._cache) > CACHE_MAX:
                self._cache.popitem(last=False)
            for fn in self._waiting.pop(path, []):
                try:
                    fn()
                except tk.TclError:
                    pass                      # il widget non c'e' piu'
        self.after(40, self._poll)

    def _request(self, path, fn):
        """Miniatura subito se pronta; altrimenti segnaposto, e fn() quando arriva."""
        im = self._cache.get(path)
        if im is not None:
            self._cache.move_to_end(path)
            return im
        first = path not in self._waiting
        self._waiting[path].append(fn)
        if first:
            with self._cond:
                self._jobs.append(path)
                self._cond.notify()
        return placeholder(path)

    def _reset_view(self):
        with self._cond:
            self._jobs.clear()
        self._waiting.clear()
        self._cards, self._columns, self._grid_box = [], 0, None
        for w in self.winfo_children():
            w.destroy()
        self._view = None

    # ------------------------------------------------------------------ dati
    def show(self, groups):
        """Mostra le proposte; se la cartella aperta esiste ancora, resta aperta."""
        folders = collections.defaultdict(list)
        for items in groups.values():
            for it in items:
                if it.get("check") is None:
                    it["check"] = ctk.BooleanVar(value=True)
                folders[folder_tidy.folder(it)].append(it)
        self.folders = dict(folders)
        if self.current is not None and not self._items(self.current):
            self.current = None
        self._render()

    def _items(self, folder):
        """File della cartella e delle sue sottocartelle."""
        return [it for f, items in self.folders.items()
                if f == folder or (folder and f.startswith(folder + "/")) for it in items]

    def _categories(self):
        """[(categoria, file)]: la piu' grande per prima, "Da rivedere" sempre in testa."""
        tot = collections.Counter()
        for f, items in self.folders.items():
            tot[f.split("/")[0]] += len(items)
        return sorted(tot.items(), key=lambda x: (x[0] != folder_tidy.REVIEW, -x[1], x[0].lower()))

    def included(self):
        return sum(1 for items in self.folders.values() for it in items if it["check"].get())

    def _changed(self):
        if self.on_change:
            self.on_change()

    # ------------------------------------------------------------------ attesa
    def busy(self, title, text):
        self.folders, self.current = {}, None
        self._reset_view()
        box = ctk.CTkFrame(self, fg_color="transparent")
        box.place(relx=0.5, rely=0.46, anchor="center")
        self._busy_img = ctk.CTkLabel(box, text="", image=pile_image([]))
        self._busy_img.pack(pady=(0, 18))
        ctk.CTkLabel(box, text=title, font=ctk.CTkFont(size=20, weight="bold")).pack()
        ctk.CTkLabel(box, text=text, text_color=ergo.MUTED, wraplength=460).pack(pady=(4, 0))
        self._view, self._recent = "busy", collections.deque(maxlen=3)

    def set_current(self, path):
        """Durante l'analisi: mostra le ultime foto guardate."""
        if self._view != "busy":
            return

        def ready():
            if self._view == "busy":
                self._recent.appendleft(self._cache[path])
                self._busy_img.configure(image=pile_image(list(self._recent)))
        self._request(path, ready)

    # ------------------------------------------------------------------ disegno
    def _render(self):
        self._shown = PAGE
        self._reset_view()
        if self.current is None:
            self._draw_gallery()
        else:
            self._draw_folder()

    def open_folder(self, folder):
        self.current = folder
        self._render()

    def close_folder(self):
        self.current = None
        self._render()

    def _make_grid(self, parent, tile_w):
        sc = ctk.CTkScrollableFrame(parent, fg_color="transparent", border_width=0)
        self._grid_box, self._tile_w = sc, tile_w
        sc._parent_canvas.bind("<Configure>", lambda e: self.after_idle(self._relayout), add="+")
        return sc

    def _relayout(self):
        """Dispone le schede su quante colonne ci stanno."""
        if self._closed or self._grid_box is None:
            return
        try:
            width = self._grid_box._parent_canvas.winfo_width() / self._get_widget_scaling()
            cols = max(1, int(width // self._tile_w))
            if width < 50 or cols == self._columns:
                return
            self._columns = cols
            for i, w in enumerate(self._cards):
                w.grid(row=i // cols, column=i % cols, padx=(0, 12), pady=(0, 12), sticky="n")
        except tk.TclError:
            pass

    def _draw_gallery(self):
        self._view = "gallery"
        sc = self._make_grid(self, CARD_W + 36)
        sc.pack(fill="both", expand=True)
        for cat, n in self._categories():
            items = self._items(cat)
            out = sum(1 for it in items if not it["check"].get())
            text = f"{pretty(cat)}\n{files_label(n)}" + (f", {out} fuori" if out else "")
            card = ctk.CTkButton(sc, text=text, compound="top", corner_radius=12, border_spacing=9,
                                 fg_color=brand.SURFACE, hover_color=brand.SURFACE_RAISED,
                                 text_color=brand.ACCENT_TEXT if cat == folder_tidy.REVIEW else brand.TEXT,
                                 font=ctk.CTkFont(size=13, weight="bold"),
                                 command=lambda c=cat: self.open_folder(c))
            self._cards.append(card)
            # prima le foto: sono subito pronte e raccontano meglio la cartella
            picks = sorted(items, key=lambda it: {"Image": 0, "Video": 1}.get(it["type"], 2))[:3]

            def refresh(b=card, ps=picks):
                # fg_color insieme all'immagine: cosi' CTkButton ricolora anche lo sfondo dietro la pila
                b.configure(image=pile_image([self._cache.get(p["path"]) or placeholder(p["path"]) for p in ps]),
                            fg_color=brand.SURFACE)
            for p in picks:
                self._request(p["path"], refresh)
            refresh()
        self._relayout()

    def _draw_folder(self):
        self._view = "folder"
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        side = ctk.CTkFrame(self, fg_color=brand.SURFACE, corner_radius=12, border_width=0)
        side.grid(row=0, column=0, sticky="nsw", padx=(0, 12))
        ctk.CTkButton(side, text="‹  Tutte le cartelle", anchor="w", fg_color="transparent",
                      hover_color=brand.SURFACE_RAISED, command=self.close_folder).pack(fill="x", padx=8, pady=(8, 4))
        lst = ctk.CTkScrollableFrame(side, fg_color="transparent", border_width=0, width=196)
        lst.pack(fill="both", expand=True, padx=2, pady=(0, 8))
        for cat, n in self._categories():
            self._side_row(lst, cat, pretty(cat), n, 0)
            subs = sorted(f for f in self.folders if f.startswith(cat + "/"))
            if cat == self.current.split("/")[0] and subs and cat:
                for f in subs:
                    self._side_row(lst, f, pretty(f.split("/", 1)[1]), len(self.folders[f]), 16)

        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nsew")
        head = ctk.CTkFrame(main, fg_color="transparent")
        head.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(head, text=" / ".join(pretty(p) for p in self.current.split("/")),
                     font=ctk.CTkFont(size=16, weight="bold")).pack(side="left", padx=(6, 0))
        items = self._items(self.current)
        self._keep = ctk.BooleanVar(value=all(it["check"].get() for it in items))
        ctk.CTkCheckBox(head, text="Riordina tutta la cartella", variable=self._keep,
                        command=self._toggle_folder).pack(side="right", padx=6)
        note = ("L'AI non era sicura: restano in «Da rivedere». Togli quelli che non vuoi spostare."
                if self.current == folder_tidy.REVIEW else "Clic su un file per lasciarlo dov'è.")
        ctk.CTkLabel(main, text=note, text_color=ergo.MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w", padx=6)
        self._make_grid(main, TILE + 28).pack(fill="both", expand=True)
        self._add_tiles()

    def _side_row(self, parent, folder, name, n, indent):
        on = folder == self.current
        if len(name) > 19:
            name = name[:18] + "…"
        ctk.CTkButton(parent, text=f"{name}  ·  {n}", anchor="w", height=30, corner_radius=8,
                      fg_color=brand.ACCENT_SOFT if on else "transparent",
                      hover_color=brand.ACCENT_SOFT_HOVER if on else brand.SURFACE_RAISED,
                      text_color=brand.ACCENT_TEXT if on else brand.TEXT,
                      command=lambda: self.open_folder(folder)).pack(fill="x", padx=(indent, 0), pady=1)

    def _add_tiles(self):
        items = self._items(self.current)
        if self._cards and getattr(self._cards[-1], "_is_more", False):
            self._cards.pop().destroy()
        for it in items[len(self._cards):self._shown]:
            self._cards.append(self._tile(it))
        left = len(items) - self._shown
        if left > 0:
            more = ctk.CTkButton(self._grid_box, text=f"Mostra altri\n{min(PAGE, left)} di {left}", width=TILE + 12,
                                 height=TILE, corner_radius=12, fg_color=brand.SURFACE, hover_color=brand.SURFACE_RAISED,
                                 text_color=brand.TEXT, command=self._more)
            more._is_more = True
            self._cards.append(more)
        self._columns = 0
        self._relayout()

    def _more(self):
        self._shown += PAGE
        self._add_tiles()

    def _tile(self, it):
        name = os.path.splitext(it["new"].split("/")[-1])[0].replace("_", " ")
        b = ctk.CTkButton(self._grid_box, text=name if len(name) <= 17 else name[:16] + "…", compound="top",
                          width=TILE + 12, corner_radius=12, border_spacing=4, fg_color="transparent",
                          hover_color=brand.SURFACE_RAISED, text_color=brand.TEXT, font=ctk.CTkFont(size=12))

        def paint():
            on = it["check"].get()
            b.configure(image=tile_image(self._cache.get(it["path"]) or placeholder(it["path"]), on),
                        text_color=brand.TEXT if on else ergo.MUTED)

        def toggle():
            it["check"].set(not it["check"].get())
            paint()
            self._keep.set(all(x["check"].get() for x in self._items(self.current)))
            self._changed()
        b.configure(command=toggle)
        b._paint = paint
        ergo.tooltip(b, f"{it['old']}\ndiventa  {it['new'].split('/')[-1]}")
        self._request(it["path"], paint)
        paint()
        return b

    def _toggle_folder(self):
        on = self._keep.get()
        for it in self._items(self.current):
            it["check"].set(on)
        for b in self._cards:
            if hasattr(b, "_paint"):
                b._paint()
        self._changed()
