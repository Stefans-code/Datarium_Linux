"""
Riordino finale delle cartelle proposte dall'AI per foto e video (Organizer).

L'AI decide un file alla volta e non vede l'insieme: qui si correggono gli errori che nascono
da questo, senza altre chiamate al modello e senza toccare il disco.

1. Live Photo: la foto e il breve .MOV con lo stesso nome restano insieme (stessa cartella e nome).
2. Documenti d'identita' (passaporto, patente...) sempre in Documenti/Identità.
3. Cartella che non c'entra con la descrizione, o "Generale": il file va in Da_Rivedere.
4. Scatti ravvicinati: si uniscono solo se la maggioranza e' netta e la cartella e' plausibile.
5. Cartelle con uno o due file: si raccolgono nella categoria, o in "Varie".

Ogni elemento e' il dict dell'Organizer: old, path, type, new ("Tipo/Categoria/Sotto/nome.ext"),
context, _ai (deciso dall'AI, non da una regola dell'utente), _review, _people.
"""
import os
import re
from collections import Counter, defaultdict

VISUAL = ("Image", "Video")
REVIEW = "Da_Rivedere"
ID_FOLDER = ("Documenti", "Identità")
MIN_UNITS = 3          # sotto questo numero una cartella non si giustifica da sola
MIN_TOTAL = 20         # con pochi file in tutto le cartelle piccole sono normali

_PHOTO_EXTS = {".jpg", ".jpeg", ".heic", ".heif"}

# Parole (inizio parola, inglese come le descrizioni) che rendono plausibile una cartella.
# Una cartella che non e' in elenco non viene giudicata: si tiene la scelta dell'AI.
_FOOD = (r"food|meal|dish|plate|bowl|pasta|pizza|bread|cheese|cake|cupcake|dessert|fruit|lemon|vegetable|tomato|sauce|"
         r"meat|fish|sushi|soup|salad|restaurant|menu|kitchen|cook|pot|pan|grill|jar|tray|can|foil|drink|beer|wine|"
         r"coffee|tea|teapot|kettle|water|juice|cocktail|mug|cup|glass|blender|ice|jelly|egg|chocolate|snack|eating")
_TOOLS = (r"tool|wrench|drill|saw|hammer|screw|tape measure|bucket|pail|pipe|box|container|machine|printer|washer|"
          r"device|camera|equipment|ladder|cable|battery|engine|toolbox|cordless")
_HOME = (r"house|home|room|bed|couch|sofa|table|chair|desk|shelf|shelves|lamp|rug|floor|door|window|wall|furniture|"
         r"bathroom|shower|sink|toilet|mirror|kitchen|pillow|curtain|cabinet|drawer|garden|yard|building|stairs|bench")
_VEHICLE = r"car|cars|truck|vehicle|motorcycle|motorbike|scooter|bus|van|taxi|driveway|parking|traffic|train|airplane|boat"
_CHILD = r"bab(y|ies)|infant|toddler|newborn|child|children|kid|kids|boy|boys|girl|girls"
_SCREEN = (r"screenshot|screen|smartphone|cell phone|home screen|app|apps|application|window title|laptop|computer|"
           r"web ?page|website|browser|chat|messag|digital image|text|video game|quote|button|icon")
_CONCEPTS = {
    "auto": _VEHICLE, "automobili": _VEHICLE, "macchine": _VEHICLE, "moto": _VEHICLE, "veicoli": _VEHICLE,
    "gatti": r"cat|cats|kitten", "gatto": r"cat|cats|kitten",
    "cani": r"dog|dogs|pupp", "cane": r"dog|dogs|pupp",
    "uccelli": r"bird|parrot|pigeon|seagull|duck|chicken|eagle|owl|feather",
    "animali": r"animal|cat|cats|kitten|dog|dogs|pupp|bird|horse|cow|sheep|fish|rabbit|insect|butterfly|lizard|pet",
    "neonati": _CHILD, "bambini": _CHILD, "figli": _CHILD,
    "cibo": _FOOD, "bevande": _FOOD, "piatti": _FOOD, "dolci": _FOOD, "ricette": _FOOD, "ristoranti": _FOOD,
    "attrezzi": _TOOLS, "utensili": _TOOLS,
    "casa": _HOME, "arredamento": _HOME, "bagno": _HOME, "cucina": _HOME + "|" + _FOOD,
    "concerti": r"concert|stage|band|guitar|singer|singing|crowd|microphone|music|perform|drum",
    "sport": r"sport|ball|workout|gym|bicycle|bike|ski|swim|running|exercise|weights|tennis|soccer|football|racket|skate|surf",
    "screenshot": _SCREEN, "conversazioni": _SCREEN, "videochiamate": _SCREEN,
    "selfie": r"selfie|mirror|posing|taking a picture",
    "identità": r"passport|licen[cs]e|identity|id card|driver card",
    "manuali": r"manual|instruction|guide|book|booklet|page|document|diagram|paper",
    "mare": r"beach|sea|ocean|water|sand|boat|wave|coast|swim", "spiaggia": r"beach|sea|ocean|water|sand|wave|coast|swim",
    "montagna": r"mountain|hill|snow|trail|hik|rock|valley|peak",
    "fiori": r"flower|plant|garden|rose|petal|bloom", "piante": r"flower|plant|garden|tree|leaf|leaves|grass",
    "matrimoni": r"wedding|bride|groom|bouquet|veil", "compleanni": r"birthday|cake|balloon|party|candle",
}
# Categorie larghe: la sottocartella va bene anche se e' solo la categoria a essere plausibile
_LOOSE = {"casa", "cibo", "animali", "screenshot", "sport"}

_ID_DOC = re.compile(r"\b(passport|driver'?s? licen[cs]e|driving licen[cs]e|identity card|id card)\b", re.I)
_SCREENSHOT = re.compile(r"\bscreenshot\b|\bhome screen\b|\bwindow title\b", re.I)


def description(item):
    """Solo cio' che si vede, senza dati tecnici, frasi negative ("There are no people, animals...")
    e modi di dire che contengono parole fuorvianti ("looking at the camera")."""
    text = re.sub(r"\[(Metadata|Trascrizione Vocius):.*", " ", str(item.get("context") or ""), flags=re.S)
    text = re.sub(r"^[A-Z_]+: ", "", text)
    text = re.sub(r"[^.:;]*\b(there are|there is) no\b[^.]*\.?", " ", text, flags=re.I)
    return re.sub(r"\b(look\w*|smil\w*|pos\w*)( up| down)? (at|for|in) (the|a) camera\b", " ", text, flags=re.I)


def _parts(item):
    return str(item.get("new") or "").split("/")


def folder(item):
    """Cartella proposta senza il tipo ("Casa/Attrezzi"), come verra' creata sul disco."""
    return "/".join(_parts(item)[1:-1])


def _set_folder(item, path):
    p = _parts(item)
    item["new"] = "/".join([p[0], path, p[-1]]) if path else "/".join([p[0], p[-1]])


def _obvious_folder(item):
    """Cartella ricavabile con certezza dalla prima frase della descrizione, o None."""
    first = description(item).split(".")[0]
    if _SCREENSHOT.search(first):
        return "Screenshot"
    found = [f for f, words in (("Animali/Cani", r"dogs?|puppy"), ("Animali/Gatti", r"cats?|kitten"))
             if re.search(r"\b(" + words + r")\b", first, re.I)]
    return found[0] if len(found) == 1 else None


def _to_review(item):
    item["new"] = f"{item['type']}/{REVIEW}/{item['old']}"
    item["_review"] = True


def _review_or_obvious(item):
    path = _obvious_folder(item)
    if path:
        _set_folder(item, path)
    else:
        _to_review(item)


def _editable(item):
    return (item.get("type") in VISUAL and item.get("_ai") and not item.get("_review")
            and not item.get("_people") and "Persone_Identificate" not in folder(item))


def plausible(item, path=None):
    """False se la cartella ha un significato noto e la descrizione non lo richiama mai."""
    desc = description(item)
    if not desc.strip():
        return True                          # niente da confrontare: decide _needs_review
    names = [n.lower().replace("_", " ") for n in (folder(item) if path is None else path).split("/") if n]
    if not names:
        return True

    def hit(name):
        words = _CONCEPTS.get(name)
        return None if words is None else bool(re.search(r"\b(" + words + r")(s|es|ing|ed)?\b", desc, re.I))
    cat, sub = hit(names[0]), hit(names[-1]) if len(names) > 1 else None
    if sub is None:
        return cat is not False
    return sub or bool(cat and names[0] in _LOOSE)


# --- 1. Live Photo -----------------------------------------------------------------------
def pair_live_photos(items):
    """Segna in ogni .MOV la foto gemella (stessa cartella e stesso nome). Ritorna quante coppie."""
    photos = {}
    for it in items:
        stem, ext = os.path.splitext(it["path"])
        if it["type"] == "Image" and ext.lower() in _PHOTO_EXTS:
            photos.setdefault(os.path.normcase(stem), it)
    n = 0
    for it in items:
        stem, ext = os.path.splitext(it["path"])
        twin = photos.get(os.path.normcase(stem))
        if it["type"] == "Video" and ext.lower() == ".mov" and twin is not None:
            it["_live_of"] = twin
            n += 1
    return n


def _follow_photo(item):
    twin = item["_live_of"]
    ext = os.path.splitext(item["old"])[1]
    p = _parts(twin)
    item["new"] = "/".join([item["type"]] + p[1:-1] + [os.path.splitext(p[-1])[0] + ext])
    if twin.get("_review"):
        item["_review"] = True
    else:
        item.pop("_review", None)


# --- 4. Scatti ravvicinati ---------------------------------------------------------------
def merge_events(items, timestamp, is_descriptive, gap_seconds=1800):
    """Pausa < 30 min e stesso tipo = stesso evento: chi e' in minoranza segue gli altri, ma solo
    con almeno 3 scatti, piu' di meta' d'accordo e una cartella che va d'accordo con la sua
    descrizione. Schermate e documenti non sono "scatti di un evento" e restano dove sono."""
    timed = []
    for it in items:
        if (_editable(it) and not is_descriptive(it["old"]) and len(_parts(it)) >= 4
                and folder(it) != "/".join(ID_FOLDER) and not _SCREENSHOT.search(description(it))):
            ts = timestamp(it)
            if ts is not None:
                timed.append((ts, it))
    timed.sort(key=lambda x: x[0])
    clusters = []
    for ts, it in timed:
        if clusters and ts - clusters[-1][-1][0] <= gap_seconds and it["type"] == clusters[-1][-1][1]["type"]:
            clusters[-1].append((ts, it))
        else:
            clusters.append([(ts, it)])
    for cl in clusters:
        if len(cl) < 3:
            continue
        winner, n = Counter(folder(it) for _, it in cl).most_common(1)[0]
        if n * 2 <= len(cl):
            continue
        for _, it in cl:
            if folder(it) != winner and plausible(it, winner):
                _set_folder(it, winner)


# --- 5. Cartelle minuscole ---------------------------------------------------------------
def merge_small_folders(items):
    units = [it for it in items if it.get("type") in VISUAL and not it.get("_live_of") and not it.get("_review")]
    if len(units) < MIN_TOTAL:
        return
    keep = "/".join(ID_FOLDER)
    size = Counter(folder(it) for it in units)
    for it in units:
        f = folder(it)
        if _editable(it) and f != keep and f.count("/") >= 1 and size[f] < MIN_UNITS:
            _set_folder(it, f.split("/")[0])
    per_cat = Counter(folder(it).split("/")[0] for it in units if folder(it) != keep)
    for it in units:
        f = folder(it)
        if (_editable(it) and f.split("/")[0] != "Documenti"
                and per_cat[f.split("/")[0]] < MIN_UNITS):
            _set_folder(it, _obvious_folder(it) or "Varie")


def _unique_names(items):
    """Due foto diverse non devono avere lo stesso percorso: il numero si aggiunge gia' qui, cosi'
    l'anteprima mostra il nome vero e la Live Photo prende lo stesso numero della sua foto."""
    used = defaultdict(set)
    for it in items:
        if it.get("_live_of") or not it.get("new"):
            continue
        p = _parts(it)
        key = "/".join(p[1:-1]).lower()
        stem, ext = os.path.splitext(p[-1])
        name, n = stem, 1
        while name.lower() in used[key]:
            name, n = f"{stem}_{n}", n + 1
        used[key].add(name.lower())
        if name != stem:
            it["new"] = "/".join(p[:-1] + [name + ext])


def tidy(items, timestamp, is_descriptive):
    """Da chiamare quando ogni elemento ha gia' 'new' e _needs_review e' stato applicato."""
    singles = [it for it in items if not it.get("_live_of")]
    for it in singles:
        if not _editable(it):
            continue
        if _ID_DOC.search(description(it)) and not _SCREENSHOT.search(description(it)):
            _set_folder(it, "/".join(ID_FOLDER))
        elif folder(it).split("/")[0].lower() == "generale":
            _review_or_obvious(it)
    merge_events(singles, timestamp, is_descriptive)
    for it in singles:
        if _editable(it) and not plausible(it):
            _review_or_obvious(it)
    merge_small_folders(items)
    _unique_names(singles)
    follow_photos(items)


def follow_photos(items):
    for it in items:
        if it.get("_live_of"):
            _follow_photo(it)
