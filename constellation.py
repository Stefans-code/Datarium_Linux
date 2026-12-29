"""
Vista "costellazione" dell'Organizer: anteprima visiva delle cartelle che Datarium sta per
creare, aperta nel browser predefinito (come i report).

- Le foto analizzate partono da una nuvola di punti al centro e finiscono nelle cartelle
  proposte; ogni cartella e' una pila con le miniature dei file che conterra'.
- Dalla pagina si puo' togliere/rimettere una cartella, cercare fra i file analizzati
  (nome, percorso proposto, descrizione AI) e creare una cartella dal risultato.
- Niente viene spostato finche' non si preme "Applica organizzazione": a quel punto la
  pagina chiama lo stesso flusso dell'app (backup ZIP + registro per l'annulla).

Il server ascolta solo su 127.0.0.1, su una porta libera scelta dal sistema, e risponde
solo agli indirizzi che contengono un token casuale: un'altra pagina web aperta nel
browser non puo' indovinarlo e quindi non puo' comandare l'app.

Tutte le modifiche ai dati dell'Organizer (spunte, nuovi percorsi) vengono eseguite sul
thread dell'interfaccia Tk tramite la funzione `run_on_ui` passata dall'app.
"""
import io
import json
import math
import os
import re
import secrets
import threading
import unicodedata
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageOps

import raw_preview

TILE = 96                 # lato di una miniatura nello sprite (px)
SPRITE_COLS = 20
MAX_TILES_PER_FOLDER = 9  # griglia 3x3 sulla pila
MAX_VIDEO_TILES = 2       # i video richiedono ffmpeg: pochi per cartella
MAX_VIDEO_TOTAL = 60
MAX_TILES_TOTAL = 900

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.webp', '.tif', '.tiff', '.gif', '.heic', '.heif'}
VIDEO_EXTS = {'.mp4', '.mov', '.m4v', '.avi', '.mkv', '.webm', '.mts', '.m2ts', '.wmv', '.3gp', '.mxf'}

# Sinonimi minimi italiano/inglese per la ricerca (le descrizioni AI possono essere in
# entrambe le lingue). Ogni gruppo vale come "uno qualsiasi di questi".
_SYN_GROUPS = [
    {"cane", "cani", "dog", "dogs", "cucciolo", "puppy"},
    {"gatto", "gatti", "cat", "cats", "kitten"},
    {"mare", "sea", "ocean", "oceano", "spiaggia", "beach", "costa", "coast"},
    {"montagna", "montagne", "mountain", "mountains", "alpi", "alps", "trekking", "hiking"},
    {"tramonto", "sunset", "alba", "sunrise", "golden"},
    {"notte", "night", "notturna", "notturno"},
    {"drone", "aerea", "aereo", "aerial", "dall'alto"},
    {"matrimonio", "wedding", "sposi", "sposa", "sposo", "bride", "groom"},
    {"cibo", "food", "piatto", "dish", "ristorante", "restaurant"},
    {"auto", "car", "macchina", "vehicle"},
    {"citta", "city", "strada", "street", "urban"},
    {"persone", "people", "persona", "person", "ritratto", "portrait", "gruppo", "group"},
    {"documento", "documenti", "document", "fattura", "invoice", "ricevuta", "receipt", "scontrino"},
    {"screenshot", "schermata", "screen"},
    {"video", "clip", "filmato"},
    {"foto", "photo", "immagine", "image"},
    {"neve", "snow", "inverno", "winter"},
    {"lago", "lake", "fiume", "river"},
    {"bosco", "foresta", "forest", "alberi", "trees"},
    {"concerto", "concert", "palco", "stage", "evento", "event"},
]
_SYN = {}
for _g in _SYN_GROUPS:
    for _w in _g:
        _SYN.setdefault(_w, set()).update(_g)
_STOP = {"di", "da", "in", "con", "il", "lo", "la", "i", "gli", "le", "un", "una", "e", "a", "del", "della",
         "dei", "delle", "the", "of", "and", "with", "my", "mie", "miei", "tutte", "tutti", "all"}


def _norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode("ascii")
    return s.lower().replace("_", " ")


def _folder_key(new_path):
    """'Image/Viaggi/Mare/foto.jpg' -> 'Image/Viaggi/Mare' (cartella di destinazione)."""
    parts = [p for p in str(new_path).split('/') if p]
    return "/".join(parts[:-1]) if len(parts) > 1 else (parts[0] if parts else "")


def _pretty(s):
    return str(s).replace("_", " ").strip()


def make_thumb(path, video_frame_fn, size=TILE):
    """Miniatura quadrata size x size (PIL RGB) o None. La usa anche preview_gallery."""
    ext = os.path.splitext(path)[1].lower()
    tmp = None
    try:
        if raw_preview.is_raw(path):
            im = raw_preview.extract_pil(path)
        elif ext in IMAGE_EXTS:
            im = Image.open(path)
            try:
                im.draft("RGB", (size * 3, size * 3))   # JPEG: decodifica gia' ridotta, molto piu' veloce
            except Exception:
                pass
        elif ext in VIDEO_EXTS and video_frame_fn:
            tmp = video_frame_fn(path)
            if not tmp:
                return None
            im = Image.open(tmp)
            im.load()
        else:
            return None
        if im is None:
            return None
        im = ImageOps.exif_transpose(im).convert("RGB")
        return ImageOps.fit(im, (size, size), Image.LANCZOS)
    except Exception:
        return None
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except OSError:
                pass


class ConstellationServer:
    """Un solo server per sessione dell'app; i dati vengono sostituiti a ogni analisi."""

    def __init__(self, run_on_ui):
        self.run_on_ui = run_on_ui        # fn(callable): esegue sul thread Tk
        self.token = secrets.token_urlsafe(18)
        self._httpd = None
        self._lock = threading.Lock()
        self.rev = 0
        self.title = ""
        self.source = ""
        self.items = []                   # dict dell'Organizer (stessi oggetti di last_groups)
        self.excluded = set()             # id(item) non spuntati
        self.tile_of = {}                 # id(item) -> indice nello sprite oppure ".ext"
        self.sprite = b""
        self.phase = "preview"            # preview | applying | done
        self.state_fn = None              # fn() -> (progress 0..1, testo, lavoro_in_corso)
        self.on_apply = None              # fn(): avvia l'organizzazione (thread Tk)
        self.on_changed = None            # fn(): ridisegna l'anteprima Tk (thread Tk)

    # ------------------------------------------------------------------ server
    @property
    def url(self):
        return f"http://127.0.0.1:{self._httpd.server_address[1]}/{self.token}/"

    def start(self, port=0):
        if self._httpd:
            return
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _route(self):
                u = urllib.parse.urlparse(self.path)
                parts = u.path.strip("/").split("/", 1)
                if not parts or parts[0] != srv.token:
                    return None, None
                return (parts[1] if len(parts) > 1 else ""), urllib.parse.parse_qs(u.query)

            def _send(self, body, ctype="application/json; charset=utf-8", code=200):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body, ensure_ascii=False).encode("utf-8")
                elif isinstance(body, str):
                    body = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path, q = self._route()
                if path is None:
                    return self._send({"error": "not found"}, code=404)
                if path == "":
                    return self._send(PAGE_HTML, "text/html; charset=utf-8")
                if path == "data.json":
                    return self._send(srv.payload())
                if path == "sprite.jpg":
                    return self._send(srv.sprite, "image/jpeg")
                if path == "state":
                    return self._send(srv.state())
                if path == "search":
                    return self._send(srv.search((q.get("q") or [""])[0]))
                return self._send({"error": "not found"}, code=404)

            def do_POST(self):
                path, _ = self._route()
                if path is None:
                    return self._send({"error": "not found"}, code=404)
                # Solo richieste JSON: un form HTML di un altro sito non puo' inviarle senza CORS
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._send({"error": "bad request"}, code=400)
                try:
                    n = min(int(self.headers.get("Content-Length") or 0), 1_000_000)
                    body = json.loads(self.rfile.read(n) or b"{}")
                except Exception:
                    return self._send({"error": "bad json"}, code=400)
                if path == "toggle":
                    return self._send(srv.toggle(str(body.get("key", "")), bool(body.get("include"))))
                if path == "addfolder":
                    return self._send(srv.add_folder(str(body.get("q", "")), str(body.get("name", ""))))
                if path == "apply":
                    return self._send(srv.apply())
                return self._send({"error": "not found"}, code=404)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def stop(self):
        if self._httpd:
            try:
                self._httpd.shutdown()
            except Exception:
                pass
            self._httpd = None

    # ------------------------------------------------------------------ dati
    def load(self, groups, excluded_ids, title, source, video_frame_fn=None, progress_cb=None, should_stop=None):
        """Prepara dati e sprite (da chiamare in un thread di lavoro: le miniature costano).
        `excluded_ids` = id() degli elementi NON spuntati, letti dal thread Tk."""
        items = [it for lst in groups.values() for it in lst]
        folders = {}
        for it in items:
            folders.setdefault(_folder_key(it.get('new', '')), []).append(it)

        # Scelta delle miniature: prima le foto, poi pochi video, i documenti come icona
        picks = []
        n_video = 0
        for key, lst in sorted(folders.items(), key=lambda kv: -len(kv[1])):
            imgs = [it for it in lst if os.path.splitext(it['path'])[1].lower() in IMAGE_EXTS or raw_preview.is_raw(it['path'])]
            vids = [it for it in lst if os.path.splitext(it['path'])[1].lower() in VIDEO_EXTS]
            chosen = imgs[:MAX_TILES_PER_FOLDER]
            room = MAX_TILES_PER_FOLDER - len(chosen)
            if room > 0 and video_frame_fn:
                take = min(room, MAX_VIDEO_TILES, MAX_VIDEO_TOTAL - n_video, len(vids))
                if take > 0:
                    chosen += vids[:take]
                    n_video += take
            picks.extend(chosen)
            if len(picks) >= MAX_TILES_TOTAL:
                picks = picks[:MAX_TILES_TOTAL]
                break

        tiles, tile_of = [], {}
        for i, it in enumerate(picks):
            if should_stop and should_stop():
                break
            im = make_thumb(it['path'], video_frame_fn)
            if im is not None:
                tile_of[id(it)] = len(tiles)
                tiles.append(im)
            if progress_cb and (i % 5 == 0 or i == len(picks) - 1):
                progress_cb((i + 1) / max(1, len(picks)))
        for it in items:
            if id(it) not in tile_of:
                ext = os.path.splitext(it['path'])[1].lower().lstrip(".")[:4] or "file"
                tile_of[id(it)] = "." + ext

        sprite = b""
        if tiles:
            rows = math.ceil(len(tiles) / SPRITE_COLS)
            sheet = Image.new("RGB", (SPRITE_COLS * TILE, rows * TILE), (13, 16, 23))
            for k, im in enumerate(tiles):
                sheet.paste(im, ((k % SPRITE_COLS) * TILE, (k // SPRITE_COLS) * TILE))
            buf = io.BytesIO()
            sheet.save(buf, "JPEG", quality=82, optimize=True)
            sprite = buf.getvalue()

        with self._lock:
            self.items = items
            self.excluded = set(excluded_ids)
            self.tile_of = tile_of
            self.sprite = sprite
            self.title = title
            self.source = source
            self.phase = "preview"
            self.rev += 1

    def _folders(self):
        folders = {}
        for it in self.items:
            folders.setdefault(_folder_key(it.get('new', '')), []).append(it)
        return folders

    def payload(self):
        with self._lock:
            out = []
            for key, lst in self._folders().items():
                parts = key.split('/')
                rel = parts[1:] if len(parts) > 1 else parts
                review = any(p.lower() == "da_rivedere" for p in rel)
                tiles = []
                for it in lst:
                    t = self.tile_of.get(id(it))
                    if isinstance(t, int):
                        tiles.append(t)
                        if len(tiles) >= MAX_TILES_PER_FOLDER:
                            break
                if len(tiles) < MAX_TILES_PER_FOLDER:   # completa con icone dei tipi di file
                    exts = []
                    for it in lst:
                        t = self.tile_of.get(id(it))
                        if isinstance(t, str) and t not in exts:
                            exts.append(t)
                    tiles += exts[:max(0, min(3, MAX_TILES_PER_FOLDER - len(tiles)))]
                included = [it for it in lst if id(it) not in self.excluded]
                out.append({
                    "key": key,
                    "name": _pretty(rel[-1]) if rel else key,
                    "parent": " / ".join(_pretty(p) for p in rel[:-1]),
                    "kind": parts[0] if len(parts) > 1 else "",
                    "count": len(lst),
                    "included": len(included),
                    "review": review,
                    "tiles": tiles,
                })
            out.sort(key=lambda f: (f["review"], -f["count"], f["name"].lower()))
            n_review = sum(f["count"] for f in out if f["review"])
            return {
                "rev": self.rev, "title": self.title, "source": self.source, "phase": self.phase,
                "total": len(self.items),
                "included": sum(1 for it in self.items if id(it) not in self.excluded),
                "review": n_review, "folders": out,
                "tile": TILE, "cols": SPRITE_COLS, "hasSprite": bool(self.sprite),
            }

    def state(self):
        prog, text, busy = (0.0, "", False)
        if self.state_fn:
            try:
                prog, text, busy = self.state_fn()
            except Exception:
                pass
        with self._lock:
            if self.phase == "applying" and not busy:
                self.phase = "done"
            return {"rev": self.rev, "phase": self.phase, "progress": prog, "text": text}

    # ------------------------------------------------------------------ azioni
    def _on_ui(self, fn, timeout=10):
        """Esegue fn sul thread Tk e ne aspetta il risultato."""
        box, ev = {}, threading.Event()

        def wrap():
            try:
                box["r"] = fn()
            except Exception as e:  # pragma: no cover - solo diagnostica
                box["e"] = str(e)
            finally:
                ev.set()
        self.run_on_ui(wrap)
        ev.wait(timeout)
        return box

    def toggle(self, key, include):
        if self.phase != "preview":
            return {"ok": False, "error": "L'organizzazione è già partita"}
        with self._lock:
            members = self._folders().get(key, [])
        if not members:
            return {"ok": False, "error": "Cartella non trovata"}

        def ui():
            for it in members:
                var = it.get('check')
                if var is not None:
                    var.set(include)
        self._on_ui(ui)
        with self._lock:
            for it in members:
                (self.excluded.discard if include else self.excluded.add)(id(it))
        return {"ok": True}

    def _match(self, q):
        words = [w for w in re.split(r"[\s,;]+", _norm(q)) if len(w) >= 2 and w not in _STOP]
        if not words:
            return [], []
        alts = [(_SYN.get(w) or {w}) | {w} for w in words]
        hits = []
        for it in self.items:
            hay = _norm(" ".join([it.get('old', ''), it.get('new', ''), it.get('context', '') or ""]))
            if all(any(a in hay for a in alt) for alt in alts):
                hits.append(it)
        return hits, words

    def search(self, q):
        with self._lock:
            hits, words = self._match(q)
            tiles = [self.tile_of[id(it)] for it in hits if isinstance(self.tile_of.get(id(it)), int)][:14]
            names = {}
            for it in hits:
                k = _folder_key(it.get('new', ''))
                names[k] = names.get(k, 0) + 1
            top = sorted(names.items(), key=lambda kv: -kv[1])[:4]
        return {"q": q, "words": words, "count": len(hits), "tiles": tiles,
                "folders": [{"name": _pretty(k.split('/')[-1]), "count": n} for k, n in top]}

    def add_folder(self, q, name):
        if self.phase != "preview":
            return {"ok": False, "error": "L'organizzazione è già partita"}
        name = re.sub(r'[\\/:*?"<>|]+', " ", name or q).strip(" .")[:60]
        if not name:
            return {"ok": False, "error": "Nome cartella vuoto"}
        with self._lock:
            hits, _ = self._match(q)
        if not hits:
            return {"ok": False, "error": "Nessun file trovato"}

        def ui():
            for it in hits:
                fname = str(it.get('new', '')).split('/')[-1] or it.get('old', 'file')
                it['new'] = f"{it.get('type', 'Other')}/{name}/{fname}"
                it['_review'] = False
                var = it.get('check')
                if var is not None:
                    var.set(True)
            if self.on_changed:
                self.on_changed()
        self._on_ui(ui)
        with self._lock:
            for it in hits:
                self.excluded.discard(id(it))
            self.rev += 1
        return {"ok": True, "count": len(hits), "name": name}

    def apply(self):
        with self._lock:
            if self.phase != "preview":
                return {"ok": False, "error": "Già avviata"}
            if not any(id(it) not in self.excluded for it in self.items):
                return {"ok": False, "error": "Nessun file da organizzare"}
            self.phase = "applying"
        res = self._on_ui(lambda: self.on_apply() if self.on_apply else False)
        if res.get("r") is False or "e" in res:
            with self._lock:
                self.phase = "preview"
            return {"ok": False, "error": res.get("e") or "Datarium è occupato: riprova tra poco"}
        return {"ok": True}


# ======================================================================================
#  Pagina (HTML + canvas). Palette Nexflamma: inchiostro #05070a, arancio #ff5e1e,
#  cristallo #00f2fe. Tutto in locale: nessuna risorsa esterna.
# ======================================================================================
PAGE_HTML = r"""<!doctype html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Datarium · Costellazione</title>
<style>
:root{--bg:#05070a;--surf:#0d1017;--raised:#131722;--line:#1f2533;--ink:#f8fafc;--mute:#94a3b8;--acc:#ff5e1e;--acc2:#ff7a45;--cry:#00f2fe;--warn:#f59e0b;color-scheme:dark}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--ink);overflow:hidden;font:500 15px/1.4 "Segoe UI",-apple-system,"SF Pro Text",Inter,Roboto,Helvetica,Arial,sans-serif}
canvas{position:fixed;inset:0;width:100vw;height:100vh;display:block}
#search{position:fixed;z-index:3;border:1.5px solid var(--line);background:var(--surf);color:var(--ink);border-radius:99px;padding:0 16px 0 40px;font:inherit;outline:none}
#search:focus{border-color:var(--cry)}
#sicon{position:fixed;z-index:4;pointer-events:none;color:var(--mute)}
#sres{position:fixed;z-index:4;display:none;background:var(--surf);border:1.5px solid var(--line);border-radius:18px;padding:14px 16px;box-shadow:0 16px 40px rgba(0,0,0,.55)}
#sres .n{font-weight:800;font-size:17px}#sres .f{color:var(--mute);font-size:13px;margin:4px 0 10px}
#sres .row{display:flex;gap:8px;align-items:center}
#sres input{flex:1;min-width:0;border:1.5px solid var(--line);background:var(--raised);color:var(--ink);border-radius:99px;padding:8px 12px;font:inherit;outline:none}
#sres .th{display:flex;gap:4px;flex-wrap:wrap;margin:0 0 10px}#sres .th canvas{position:static;width:40px;height:40px;border-radius:6px}
.btn{border:0;border-radius:99px;padding:10px 20px;font:inherit;font-weight:800;cursor:pointer;background:var(--acc);color:#0a0a0a;white-space:nowrap}
.btn:hover{background:var(--acc2)}.btn:disabled{opacity:.45;cursor:default}
.btn.ghost{background:transparent;color:var(--ink);border:1.5px solid var(--line)}.btn.ghost:hover{border-color:#3a4458}
#tip{position:fixed;z-index:5;display:none;width:300px;background:var(--surf);border:1.5px solid var(--line);border-radius:18px;padding:14px 16px;box-shadow:0 16px 40px rgba(0,0,0,.6)}
#tip .t{font-weight:800;font-size:17px;letter-spacing:-.01em}#tip .p{color:var(--mute);font-size:12.5px;margin:2px 0 8px;word-break:break-word}
#tip .c{color:var(--cry);font-weight:700;font-size:13px;margin-bottom:10px}
#bar{position:fixed;left:0;right:0;bottom:0;z-index:4;background:rgba(5,7,10,.92);border-top:1.5px solid var(--line);padding:12px 22px;display:flex;align-items:center;gap:14px;flex-wrap:wrap;backdrop-filter:blur(6px)}
#bar .sp{flex:1}#bar .txt b{font-weight:800}#bar .fine{color:var(--mute);font-size:13px}
#prog{display:none;flex:1;min-width:160px;height:10px;background:var(--line);border-radius:99px;overflow:hidden}#prog i{display:block;height:100%;width:0;background:var(--acc);border-radius:99px;transition:width .4s}
#toast{position:fixed;z-index:6;left:50%;top:150px;transform:translateX(-50%);background:var(--raised);border:1.5px solid var(--line);border-radius:99px;padding:8px 18px;font-weight:700;display:none}
#replay{position:fixed;right:14px;bottom:76px;z-index:3;opacity:.25}#replay:hover{opacity:1}
</style></head><body>
<canvas id="cv"></canvas>
<span id="sicon">&#9906;</span><input id="search" type="text" autocomplete="off" placeholder="Cerca nei file analizzati, es. drone tramonto" aria-label="Cerca">
<div id="sres"><div class="n" id="sn"></div><div class="f" id="sf"></div><div class="th" id="sth"></div>
 <div class="row"><input id="sname" type="text" maxlength="60" aria-label="Nome nuova cartella"><button class="btn" id="sadd">Crea cartella</button></div></div>
<div id="tip"><div class="t" id="tt"></div><div class="p" id="tp"></div><div class="c" id="tc"></div><button class="btn ghost" id="tbtn"></button></div>
<div id="toast"></div>
<button class="btn ghost" id="replay" title="Rivedi l'animazione">&#8635;</button>
<div id="bar"><span class="txt" id="btxt"></span><div id="prog"><i id="progi"></i></div><span class="fine" id="bfine"></span><span class="sp"></span>
 <button class="btn" id="apply">Applica organizzazione</button></div>
<script>
"use strict";
const BASE=location.pathname.replace(/[^/]*$/,'');
const $=id=>document.getElementById(id);
const cv=$('cv'),ctx=cv.getContext('2d');
const CW=1600,CH=1000,CX=800,CY=585;
const COL={bg:'#05070a',surf:'#0d1017',raised:'#131722',line:'#1f2533',ink:'#f8fafc',mute:'#94a3b8',acc:'#ff5e1e',cry:'#00f2fe',warn:'#f59e0b'};
let D=null,SPR=null,F=[],NET=[],LINKS=[],PART=[],T0=performance.now(),PHASE='preview',PROG=0,hover=-1,pinned=-1,mx=-1,my=-1,TF={s:1,ox:0,oy:0},REV=-1;
const fmt=n=>Math.round(n).toLocaleString('it-IT');
const cl=(v,a=0,b=1)=>Math.max(a,Math.min(b,v));
const eo=u=>1-Math.pow(1-cl(u),3);
let seed=7;const R=()=>(seed=(seed*16807)%2147483647)/2147483647;
async function api(p,body){const r=await fetch(BASE+p,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});return r.json()}
function toast(s){const t=$('toast');t.textContent=s;t.style.display='block';clearTimeout(toast.h);toast.h=setTimeout(()=>t.style.display='none',2600)}

// ---------- rete centrale (nuvola di punti collegati)
function buildNet(){seed=11;NET=[];LINKS=[];
 for(let i=0;i<230;i++){const a=R()*Math.PI*2,r=Math.pow(R(),.62);NET.push({x:CX+Math.cos(a)*r*235,y:CY+Math.sin(a)*r*190,ph:R()*6.28,sp:.3+R()*.5})}
 for(let i=0;i<NET.length;i++){const d=NET.map((n,j)=>[j,(n.x-NET[i].x)**2+(n.y-NET[i].y)**2]).sort((a,b)=>a[1]-b[1]);for(let k=1;k<=3;k++)if(d[k][0]>i)LINKS.push([i,d[k][0]])}}
function nodePos(n,t){return[n.x+Math.sin(t*n.sp+n.ph)*4,n.y+Math.cos(t*n.sp*.8+n.ph)*4]}

// ---------- disposizione delle cartelle intorno alla rete
function layout(){const N=F.length;if(!N)return;
 const top=190,bot=CH-110,left=40,right=CW-40;
 let cell=170,cells=[];
 for(;cell>=70;cell-=8){cells=[];const cols=Math.floor((right-left)/cell),rows=Math.floor((bot-top)/cell);
  const gx=left+((right-left)-cols*cell)/2,gy=top+((bot-top)-rows*cell)/2;
  for(let r=0;r<rows;r++)for(let c=0;c<cols;c++){const x=gx+c*cell+cell/2,y=gy+r*cell+cell/2;
   const ex=(x-CX)/(270+cell*.55),ey=(y-CY)/(215+cell*.5);if(ex*ex+ey*ey<1)continue;cells.push({x,y,d:Math.hypot((x-CX)*.8,y-CY)})}
  if(cells.length>=N)break}
 cells.sort((a,b)=>a.d-b.d);
 // le cartelle grandi vicino al centro, mescolando sinistra/destra
 const used=new Set(),maxC=Math.max(...F.map(f=>f.count));seed=23;
 F.forEach((f,i)=>{let best=-1;for(let k=0;k<cells.length;k++){if(used.has(k))continue;best=k;break}
  if(best<0){f.hidden=true;return}used.add(best);const c=cells[best];
  const rel=Math.sqrt(f.count/maxC);f.sz=cell*(.42+.30*rel);f.x=c.x+(R()-.5)*cell*.18;f.y=c.y+(R()-.5)*cell*.14-8;f.hidden=false;
  f.anchor=NET.reduce((b,n,j)=>{const d=(n.x-f.x)**2+(n.y-f.y)**2;return d<b[1]?[j,d]:b},[0,1e12])[0]});
 const visible=F.filter(f=>!f.hidden).length;F.forEach((f,i)=>f.at=.5+(visible>1?i/(visible-1):0)*3.6)}

// ---------- disegno
function rr(x,y,w,h,r){ctx.beginPath();if(ctx.roundRect){ctx.roundRect(x,y,w,h,r);return}
 r=Math.min(r,w/2,h/2);ctx.moveTo(x+r,y);ctx.arcTo(x+w,y,x+w,y+h,r);ctx.arcTo(x+w,y+h,x,y+h,r);ctx.arcTo(x,y+h,x,y,r);ctx.arcTo(x,y,x+w,y,r);ctx.closePath()}
function txt(s,x,y,size,col,al,w,stroke){ctx.font=`${w||600} ${size}px "Segoe UI",-apple-system,Inter,Roboto,Arial,sans-serif`;ctx.textAlign=al||'left';ctx.textBaseline='alphabetic';
 if(stroke){ctx.lineJoin='round';ctx.strokeStyle=COL.bg;ctx.lineWidth=size*.34;ctx.strokeText(s,x,y)}ctx.fillStyle=col;ctx.fillText(s,x,y)}
function fit(s,size,w,maxw){ctx.font=`${w||600} ${size}px "Segoe UI",-apple-system,Inter,Roboto,Arial,sans-serif`;if(ctx.measureText(s).width<=maxw)return s;while(s.length>3&&ctx.measureText(s+'…').width>maxw)s=s.slice(0,-1);return s+'…'}
function tile(t,x,y,s){if(typeof t==='number'&&SPR){const c=D.cols,ts=D.tile;ctx.drawImage(SPR,(t%c)*ts,Math.floor(t/c)*ts,ts,ts,x,y,s,s)}
 else{ctx.fillStyle=COL.raised;ctx.fillRect(x,y,s,s);ctx.strokeStyle=COL.line;ctx.lineWidth=1;ctx.strokeRect(x+.5,y+.5,s-1,s-1);
  if(s>=18)txt(String(t||'').toUpperCase(),x+s/2,y+s/2+s*.12,Math.max(7,s*.3),COL.mute,'center',800)}}
function drawFolder(f,i,t){if(f.hidden)return;const k=eo((t-f.at)/.9);if(k<=0)return;
 const s=f.sz*(.6+.4*k),x=f.x-s/2,y=f.y-s/2,off=f.included===0,hov=(i===hover||i===pinned);
 ctx.save();ctx.globalAlpha=k*(off?.28:1);
 // pila: due fogli dietro, leggermente ruotati
 for(const [a,dx,dy] of [[-.07,-5,4],[.05,5,2]]){ctx.save();ctx.translate(f.x+dx,f.y+dy);ctx.rotate(a);rr(-s/2,-s/2,s,s,s*.09);ctx.fillStyle='#0a0d13';ctx.fill();ctx.strokeStyle=COL.line;ctx.lineWidth=1.5;ctx.stroke();ctx.restore()}
 rr(x,y,s,s,s*.09);ctx.fillStyle=COL.surf;ctx.fill();ctx.lineWidth=hov?2.5:1.5;ctx.strokeStyle=hov?COL.acc:(f.review?'rgba(245,158,11,.55)':'#2a3242');ctx.stroke();
 const n=f.tiles.length,g=n>=7?3:n>=2?2:1,pad=s*.08,gap=Math.max(1.5,s*.025),ts=(s-pad*2-gap*(g-1))/g;
 ctx.save();rr(x+pad,y+pad,s-pad*2,s-pad*2,s*.05);ctx.clip();
 for(let j=0;j<g*g;j++){const tx=x+pad+(j%g)*(ts+gap),ty=y+pad+Math.floor(j/g)*(ts+gap);if(j<n)tile(f.tiles[j],tx,ty,ts);else{ctx.fillStyle='#0a0d13';ctx.fillRect(tx,ty,ts,ts)}}
 ctx.restore();
 const lab=fit(f.name,15,700,Math.max(90,f.sz*1.35)),cnt=fmt(f.count*eo((t-f.at)/1.6));
 const ly=y+s+19;ctx.font='700 15px "Segoe UI",sans-serif';const lw=ctx.measureText(lab).width;ctx.font='700 13px "Segoe UI",sans-serif';const cw=ctx.measureText(cnt).width;
 const lx=f.x-(lw+8+cw)/2;txt(lab,lx,ly,15,f.review?COL.warn:COL.ink,'left',700,true);txt(cnt,lx+lw+8,ly,13,COL.cry,'left',700,true);
 if(off){ctx.strokeStyle=COL.mute;ctx.lineWidth=1.5;ctx.beginPath();ctx.moveTo(lx,ly-5);ctx.lineTo(lx+lw,ly-5);ctx.stroke()}
 ctx.restore()}
function draw(){const now=performance.now(),t=(now-T0)/1000,W=innerWidth,H=innerHeight,dpr=devicePixelRatio||1;
 if(cv.width!==Math.round(W*dpr)){cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr)}
 const s=Math.min(W/CW,H/CH),ox=(W-CW*s)/2,oy=(H-CH*s)/2;TF={s,ox,oy};
 ctx.setTransform(dpr,0,0,dpr,0,0);ctx.fillStyle=COL.bg;ctx.fillRect(0,0,W,H);ctx.setTransform(dpr*s,0,0,dpr*s,dpr*ox,dpr*oy);
 // bagliore caldo al centro
 const gl=ctx.createRadialGradient(CX,CY,10,CX,CY,420);gl.addColorStop(0,'rgba(255,94,30,.10)');gl.addColorStop(1,'rgba(255,94,30,0)');ctx.fillStyle=gl;ctx.fillRect(0,0,CW,CH);
 if(!D){txt('Preparo la costellazione…',CX,CY,30,COL.mute,'center',700);return requestAnimationFrame(draw)}
 const vis=F.filter(f=>!f.hidden),endT=vis.length?vis[vis.length-1].at+1.6:1,fin=t>endT,fade=cl((t-.3)/endT);
 // rete
 const P=NET.map(n=>nodePos(n,t));ctx.lineWidth=1;
 ctx.strokeStyle=`rgba(148,163,184,${.20-.08*fade})`;ctx.beginPath();for(const [a,b] of LINKS){ctx.moveTo(P[a][0],P[a][1]);ctx.lineTo(P[b][0],P[b][1])}ctx.stroke();
 // fili verso le cartelle
 ctx.strokeStyle='rgba(0,242,254,.10)';ctx.beginPath();for(const f of vis){if(t<f.at)continue;const p=P[f.anchor];ctx.moveTo(p[0],p[1]);ctx.lineTo(f.x,f.y)}ctx.stroke();
 for(let i=0;i<P.length;i++){const a=.35+.45*Math.abs(Math.sin(t*.7+NET[i].ph));ctx.fillStyle=`rgba(226,232,240,${a*(1-.4*fade)})`;ctx.fillRect(P[i][0]-1.2,P[i][1]-1.2,2.4,2.4)}
 // particelle: file che volano dalla rete alle cartelle
 if(!fin&&vis.length){for(let k=0;k<3;k++){const f=vis[Math.floor(R()*vis.length)];if(t>=f.at-.4&&t<f.at+1.2){const n=NET[Math.floor(R()*NET.length)];PART.push({x0:n.x,y0:n.y,f,b:t,d:.7+R()*.6})}}}
 PART=PART.filter(p=>t-p.b<p.d);for(const p of PART){const u=eo((t-p.b)/p.d),x=p.x0+(p.f.x-p.x0)*u,y=p.y0+(p.f.y-p.y0)*u;ctx.fillStyle=`rgba(255,94,30,${.9-.6*u})`;ctx.beginPath();ctx.arc(x,y,2.6-1.2*u,0,6.29);ctx.fill()}
 vis.forEach(f=>drawFolder(f,F.indexOf(f),t));
 // centro
 const done=PHASE==='done',cTxt=done?'Tutto ordinato.':PHASE==='applying'?'Sposto…':(fin?'Tutto pronto.':'Ordino…');
 txt(cTxt,CX,CY+14,fin?52:40,COL.ink,'center',800,true);
 if(fin&&PHASE==='preview')txt('Niente è stato ancora spostato',CX,CY+48,16,COL.mute,'center',600,true);
 if(PHASE==='applying'){txt(`Sposto i file… ${Math.round(PROG*100)}%`,CX,CY+50,17,COL.acc,'center',700,true)}
 drawHeader(t,endT,fin);
 requestAnimationFrame(draw)}
function drawHeader(t,endT,fin){
 // marchio + titolo
 rr(44,34,30,30,8);ctx.fillStyle=COL.acc;ctx.fill();txt('D',59,56,19,'#0a0a0a','center',900);
 txt('Datarium',86,56,21,COL.ink,'left',800);ctx.font='800 21px "Segoe UI",sans-serif';const bw=ctx.measureText('Datarium').width;
 txt(fit('Riordina · '+(D.title||''),13,600,330),86+bw+12,55,13,COL.mute,'left',600);
 const nf=F.filter(f=>f.included>0).length,nall=F.length,shown=F.filter(f=>!f.hidden&&t>=f.at).length;
 const head=PHASE==='done'?`Ordinato in ${nf} cartelle.`:(fin?`${fmt(D.included)} file → ${nf} cartelle.`:`Ordino in ${nall} cartelle…`);
 txt(head,CX,58,30,COL.ink,'center',800);
 // barra numeri
 rr(44,88,CW-88,76,20);ctx.fillStyle=COL.surf;ctx.fill();ctx.strokeStyle=COL.line;ctx.lineWidth=1.5;ctx.stroke();
 const k=endT>0?cl(t/endT):1,cols=[['File analizzati',fmt(D.total*eo(k*1.4))],['Da organizzare',fmt(D.included*eo(k))],['Cartelle pronte',`${shown} di ${nall}`],['Da rivedere',fmt(D.review*eo(k))]];
 const cw=(CW-88-260)/4;cols.forEach((c,i)=>{const x=72+i*cw;if(i){ctx.fillStyle=COL.line;ctx.fillRect(x-24,104,1.5,44)}txt(c[0],x,116,13,COL.mute,'left',600);txt(c[1],x,146,26,i===3&&D.review?COL.warn:COL.ink,'left',800)});
 const st=PHASE==='done'?'✓ Organizzato':PHASE==='applying'?'Sposto i file…':(fin?'✓ Anteprima pronta':'Analizzo…');txt(st,CW-76,132,15,fin||PHASE!=='preview'?COL.cry:COL.mute,'right',700)}

// ---------- interazione
function toCanvas(e){return[(e.clientX-TF.ox)/TF.s,(e.clientY-TF.oy)/TF.s]}
function hit(x,y){for(let i=F.length-1;i>=0;i--){const f=F[i];if(f.hidden)continue;const h=f.sz/2+6;if(x>f.x-h&&x<f.x+h&&y>f.y-h&&y<f.y+h+26)return i}return-1}
cv.addEventListener('mousemove',e=>{const [x,y]=toCanvas(e);const h=hit(x,y);if(h!==hover){hover=h;cv.style.cursor=h>=0?'pointer':'default';if(pinned<0)showTip(h)}});
cv.addEventListener('click',e=>{const [x,y]=toCanvas(e);const h=hit(x,y);pinned=h;showTip(h);$('sres').style.display='none'});
function showTip(i){const tp=$('tip');if(i<0||!F[i]){tp.style.display='none';return}const f=F[i];
 $('tt').textContent=f.name;$('tp').textContent=[f.kind,f.parent].filter(Boolean).join(' · ')||'Cartella principale';
 $('tc').textContent=`${fmt(f.count)} file`+(f.review?' · l\'AI non era sicura':'')+(f.included===0?' · esclusa':(f.included<f.count?` · ${fmt(f.included)} inclusi`:''));
 const b=$('tbtn');b.textContent=f.included===0?'Rimetti questa cartella':'Togli questa cartella';b.disabled=PHASE!=='preview';
 b.onclick=async()=>{const inc=f.included===0;const r=await api('toggle',{key:f.key,include:inc});if(r.ok){f.included=inc?f.count:0;D.included=F.reduce((s,x)=>s+x.included,0);toast(inc?`«${f.name}» rimessa`:`«${f.name}» tolta: quei file restano dove sono`);showTip(i);updBar()}else toast(r.error||'Errore')};
 const px=TF.ox+(f.x+f.sz/2+18)*TF.s,py=TF.oy+(f.y-f.sz/2)*TF.s;tp.style.display='block';
 tp.style.left=Math.min(px,innerWidth-320)+'px';tp.style.top=Math.max(10,Math.min(py,innerHeight-200))+'px'}
$('tip').addEventListener('mouseleave',()=>{if(pinned<0)$('tip').style.display='none'});

// ricerca
function placeSearch(){const {s,ox,oy}=TF,w=360*s,x=ox+(CW-44)*s-w,y=oy+36*s,h=34*s;const si=$('search');
 Object.assign(si.style,{left:x+'px',top:y+'px',width:w+'px',height:h+'px',fontSize:Math.max(12,14*s)+'px'});
 Object.assign($('sicon').style,{left:(x+14*s)+'px',top:(y+h/2-9*s)+'px',fontSize:(16*s)+'px'});
 Object.assign($('sres').style,{left:x+'px',top:(y+h+8)+'px',width:Math.max(300,w)+'px'})}
let sT=0;$('search').addEventListener('input',()=>{clearTimeout(sT);sT=setTimeout(doSearch,250)});
$('search').addEventListener('keydown',e=>{if(e.key==='Escape'){$('search').value='';$('sres').style.display='none'}});
async function doSearch(){const q=$('search').value.trim();const box=$('sres');if(!q){box.style.display='none';return}
 const r=await api('search?q='+encodeURIComponent(q));if($('search').value.trim()!==q)return;
 $('sn').textContent=r.count?`${fmt(r.count)} file trovati`:'Nessun file trovato';
 $('sf').textContent=r.count?('Ora in: '+r.folders.map(f=>`${f.name} (${f.count})`).join(', ')):'Prova con un\'altra parola (es. mare, drone, notte).';
 const th=$('sth');th.innerHTML='';if(SPR)for(const t of r.tiles){const c=document.createElement('canvas');c.width=c.height=80;c.getContext('2d').drawImage(SPR,(t%D.cols)*D.tile,Math.floor(t/D.cols)*D.tile,D.tile,D.tile,0,0,80,80);th.appendChild(c)}
 $('sname').value=q.charAt(0).toUpperCase()+q.slice(1);$('sadd').disabled=!r.count||PHASE!=='preview';box.querySelector('.row').style.display=r.count?'flex':'none';box.style.display='block'}
$('sadd').onclick=async()=>{const r=await api('addfolder',{q:$('search').value.trim(),name:$('sname').value.trim()});
 if(r.ok){toast(`Cartella «${r.name}» creata con ${fmt(r.count)} file`);$('sres').style.display='none';$('search').value='';await load(true)}else toast(r.error||'Errore')};

// barra in basso
function updBar(){if(!D)return;const nf=F.filter(f=>f.included>0).length;
 if(PHASE==='done'){$('btxt').innerHTML=`✓ <b>${fmt(D.included)} file organizzati</b> in ${nf} cartelle`;$('bfine').textContent='Ci hai ripensato? In Datarium c\'è «↩ Annulla riordino».';$('apply').style.display='none';$('prog').style.display='none';return}
 if(PHASE==='applying'){$('btxt').innerHTML='<b>Sposto i file…</b>';$('prog').style.display='block';$('progi').style.width=Math.round(PROG*100)+'%';$('bfine').textContent='';$('apply').disabled=true;return}
 $('btxt').innerHTML=`<b>${fmt(D.included)} file → ${nf} cartelle</b>`;$('bfine').textContent='Niente viene cancellato · prima dello spostamento Datarium fa un backup ZIP · puoi annullare';
 $('apply').disabled=!D.included;$('apply').style.display='';$('prog').style.display='none'}
$('apply').onclick=async()=>{const nf=F.filter(f=>f.included>0).length;
 if(!confirm(`Sposto ${fmt(D.included)} file in ${nf} cartelle?\n\nPrima viene creato un backup ZIP e dopo puoi annullare da Datarium. Niente viene cancellato.`))return;
 const r=await api('apply',{});if(r.ok){PHASE='applying';PROG=0;updBar();toast('Organizzazione avviata')}else toast(r.error||'Errore')};
$('replay').onclick=()=>{T0=performance.now();PART=[]};

// ---------- dati
async function load(keepAnim){const d=await api('data.json');D=d;REV=d.rev;PHASE=d.phase;
 F=d.folders.map(f=>Object.assign({},f));layout();
 if(keepAnim){F.forEach(f=>{f.at=-10})}
 if(d.hasSprite){const im=new Image();im.onload=()=>{SPR=im};im.src=BASE+'sprite.jpg?r='+d.rev}else SPR=null;
 if(!keepAnim){T0=performance.now();PART=[]}updBar()}
async function poll(){try{const s=await api('state');PROG=s.progress||0;
  if(s.rev!==REV){const was=REV;await load(was>=0&&s.phase!=='preview'?true:false)}
  if(s.phase!==PHASE){PHASE=s.phase;if(PHASE==='done')toast('Fatto: file organizzati')}
  updBar()}catch(e){$('btxt').innerHTML='<b>Datarium non risponde</b>';$('bfine').textContent='Se hai chiuso l\'app questa pagina non funziona più.'}
 setTimeout(poll,PHASE==='applying'?600:1500)}
addEventListener('resize',()=>{placeSearch();showTip(pinned>=0?pinned:-1)});
buildNet();requestAnimationFrame(draw);setTimeout(placeSearch,30);load(false).then(placeSearch);setTimeout(poll,1500);
</script></body></html>
"""
