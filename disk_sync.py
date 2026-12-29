"""
disk_sync.py — Confronto e sincronizzazione di due dischi/cartelle (A e B) per Datarium.

Logica pura, senza UI. Il confronto e' per percorso relativo:
  solo in A / solo in B / stesso percorso ma contenuto diverso / identici.
Il contenuto si verifica con l'hash solo quando serve: dimensioni diverse = diverso;
stessa dimensione e data (tolleranza 2 s, FAT/exFAT) = identico; stessa dimensione ma
data diversa = hash su entrambi i lati. Con deep=True hash di TUTTI i file.

Cartelle rinominate: lo stesso file con percorsi diversi sui due lati diventa una riga
"spostato" (basta rinominarlo, niente ricopia); se una cartella viene rinominata DURANTE la
sincronizzazione, FolderTracker la segue e la copia continua nel nome nuovo.

Sincronizzazione (stile FreeFileSync): ogni riga ha un'AZIONE, deducibile dalla modalita'
e modificabile a mano. Nulla viene cancellato davvero: i file eliminati o sovrascritti
vengono spostati in <disco>/_Datarium_Sync_Cestino/<data-ora>/ e restano recuperabili.
"""
import fnmatch
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor

TRASH_DIR = "_Datarium_Sync_Cestino"
IGNORED_NAMES = {".ds_store", "thumbs.db", "desktop.ini", "$recycle.bin",
                 "system volume information", ".spotlight-v100", ".trashes",
                 ".fseventsd", ".temporaryitems", TRASH_DIR.lower()}
MTIME_TOLERANCE = 2.0  # secondi (granularita' FAT/exFAT)
CHUNK = 8 * 1024 * 1024
PART_SUFFIX = ".dsync-part"

ONLY_A, ONLY_B, DIFFERENT, IDENTICAL, MOVED = "only_a", "only_b", "different", "identical", "moved"
A2B, B2A, SKIP, DEL_A, DEL_B = "a2b", "b2a", "skip", "del_a", "del_b"
MV_A, MV_B = "mv_a", "mv_b"  # riga MOVED: sposta il file in A (o in B) allo stesso percorso dell'altro lato

MODES = {
    "Aggiorna A → B (copia il nuovo, non elimina)": "update",
    "Bidirezionale (vince il file più recente)": "twoway",
    "Specchio A → B (B diventa uguale ad A)": "mirror_ab",
    "Specchio B → A (A diventa uguale a B)": "mirror_ba",
}


def _make_hasher():
    try:
        import xxhash
        return xxhash.xxh64()
    except ImportError:
        import hashlib
        return hashlib.sha256()


def hash_file(path, progress_cb=None):
    h = _make_hasher()
    buf = bytearray(CHUNK)
    view = memoryview(buf)
    with open(path, "rb", buffering=0) as f:
        while True:
            n = f.readinto(buf)
            if not n:
                break
            h.update(view[:n])
            if progress_cb:
                progress_cb(n)
    return h.hexdigest()


def _excluded(rel, patterns):
    if not patterns:
        return False
    parts = rel.split("/")
    for pat in patterns:
        if fnmatch.fnmatch(rel.lower(), pat) or any(fnmatch.fnmatch(p.lower(), pat) for p in parts):
            return True
    return False


def parse_exclude(text):
    return [p.strip().lower() for p in (text or "").replace(";", ",").split(",") if p.strip()]


def scan_tree(root, exclude=None, cancel=None):
    """{percorso_relativo: (size, mtime)} con separatore normalizzato a '/'."""
    out = {}
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in IGNORED_NAMES]
        if cancel is not None and cancel():
            break
        for name in files:
            if name.lower() in IGNORED_NAMES or name.startswith("._") or name.endswith(PART_SUFFIX):
                continue
            p = os.path.join(cur, name)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if _excluded(rel, exclude):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            out[rel] = (st.st_size, st.st_mtime)
    return out


def compare(root_a, root_b, deep=False, exclude=None, status_cb=None, cancel=None):
    """Lista di dict ordinata per percorso: {rel, status, a, b, note} con a/b = (size, mtime)|None."""
    if status_cb:
        status_cb("Scansione disco A e disco B...")
    with ThreadPoolExecutor(max_workers=2) as ex:
        fa = ex.submit(scan_tree, root_a, exclude, cancel)
        fb = ex.submit(scan_tree, root_b, exclude, cancel)
        a, b = fa.result(), fb.result()

    rows, to_hash = [], []
    for rel in sorted(set(a) | set(b), key=str.lower):
        ia, ib = a.get(rel), b.get(rel)
        if ia and not ib:
            rows.append({"rel": rel, "status": ONLY_A, "a": ia, "b": None, "note": "manca in B"})
        elif ib and not ia:
            rows.append({"rel": rel, "status": ONLY_B, "a": None, "b": ib, "note": "manca in A"})
        elif ia[0] != ib[0]:
            rows.append({"rel": rel, "status": DIFFERENT, "a": ia, "b": ib, "note": "dimensione diversa"})
        elif not deep and abs(ia[1] - ib[1]) <= MTIME_TOLERANCE:
            rows.append({"rel": rel, "status": IDENTICAL, "a": ia, "b": ib, "note": ""})
        else:
            row = {"rel": rel, "status": IDENTICAL, "a": ia, "b": ib, "note": ""}
            rows.append(row)
            to_hash.append(row)

    if to_hash:
        total = len(to_hash)
        done = [0]

        # Un thread per disco: A e B si leggono in parallelo, ogni disco in sequenza.
        def _hash_side(side):
            root = root_a if side == "a" else root_b
            res = {}
            for row in to_hash:
                if cancel is not None and cancel():
                    break
                try:
                    res[row["rel"]] = hash_file(os.path.join(root, row["rel"].replace("/", os.sep)))
                except OSError as e:
                    res[row["rel"]] = f"Error: {e}"
                if side == "a":
                    done[0] += 1
                    if status_cb:
                        status_cb(f"Verifica contenuto {done[0]}/{total}: {row['rel']}")
            return res

        with ThreadPoolExecutor(max_workers=2) as ex:
            fha, fhb = ex.submit(_hash_side, "a"), ex.submit(_hash_side, "b")
            ha, hb = fha.result(), fhb.result()
        for row in to_hash:
            x, y = ha.get(row["rel"]), hb.get(row["rel"])
            bad = x is None or y is None or x.startswith("Error") or y.startswith("Error")
            if bad or x != y:
                row["status"] = DIFFERENT
                row["note"] = "non verificabile" if bad else "stessa dimensione, contenuto diverso"
    return _pair_moves(rows, root_a, root_b, deep)


def _pair_moves(rows, root_a, root_b, deep):
    """Cartelle rinominate o file spostati: lo stesso file (nome, dimensione, data) che e'
    "solo in A" con un percorso e "solo in B" con un altro diventa UNA riga MOVED con rel_b.
    Cosi' non si ricopia tutto: basta spostarlo. Nei casi ambigui le righe restano come sono."""
    def key(rel, info):
        return rel.rsplit("/", 1)[-1].lower(), info[0]

    only_a = [r for r in rows if r["status"] == ONLY_A and r["a"][0] > 0]
    only_b = [r for r in rows if r["status"] == ONLY_B and r["b"][0] > 0]
    by_a, by_b = {}, {}
    for r in only_a:
        by_a.setdefault(key(r["rel"], r["a"]), []).append(r)
    for r in only_b:
        by_b.setdefault(key(r["rel"], r["b"]), []).append(r)
    drop = set()
    for k, ras in by_a.items():
        rbs = by_b.get(k, [])
        if len(ras) != 1 or len(rbs) != 1:
            continue
        ra, rb = ras[0], rbs[0]
        if abs(ra["a"][1] - rb["b"][1]) > MTIME_TOLERANCE:
            continue
        if deep:
            try:
                if hash_file(os.path.join(root_a, ra["rel"].replace("/", os.sep))) !=                         hash_file(os.path.join(root_b, rb["rel"].replace("/", os.sep))):
                    continue
            except OSError:
                continue
        folder = rb["rel"].rsplit("/", 1)[0] if "/" in rb["rel"] else "(radice)"
        ra.update(status=MOVED, b=rb["b"], rel_b=rb["rel"], note=f"in B è in: {folder}")
        drop.add(id(rb))
    return [r for r in rows if id(r) not in drop]


# ---------------------------------------------------------------- azioni

def allowed_actions(row, mode):
    """Azioni tra cui l'utente puo' scegliere per una riga (la prima e' quella di default)."""
    st = row["status"]
    mirror = mode in ("mirror_ab", "mirror_ba")
    if st == ONLY_A:
        acts = [A2B, SKIP] + ([DEL_A] if mirror else [])
    elif st == ONLY_B:
        acts = [B2A, SKIP] + ([DEL_B] if mirror else [])
    elif st == DIFFERENT:
        acts = [A2B, B2A, SKIP]
    elif st == MOVED:
        acts = [MV_B, MV_A, SKIP]
    else:
        acts = [SKIP]
    return acts


def default_action(row, mode):
    st = row["status"]
    if st == IDENTICAL:
        return SKIP
    if st == MOVED:
        # stesso file con un altro percorso: negli specchi si allinea, altrimenti si lascia
        # com'e' (i dati ci sono gia' tutti, non serve ricopiarli)
        return {"mirror_ab": MV_B, "mirror_ba": MV_A}.get(mode, SKIP)
    if mode == "update":
        if st == ONLY_A:
            return A2B
        if st == ONLY_B:
            return SKIP
        return A2B if row["a"][1] > row["b"][1] + MTIME_TOLERANCE else SKIP
    if mode == "twoway":
        if st == ONLY_A:
            return A2B
        if st == ONLY_B:
            return B2A
        if row["a"][1] > row["b"][1] + MTIME_TOLERANCE:
            return A2B
        if row["b"][1] > row["a"][1] + MTIME_TOLERANCE:
            return B2A
        return SKIP  # stessa data ma contenuto diverso: conflitto, decide l'utente
    if mode == "mirror_ab":
        return {ONLY_A: A2B, ONLY_B: DEL_B, DIFFERENT: A2B}[st]
    if mode == "mirror_ba":
        return {ONLY_A: DEL_A, ONLY_B: B2A, DIFFERENT: B2A}[st]
    return SKIP


def summarize(rows):
    """Riepilogo delle azioni scelte (row['action'])."""
    s = {"a2b": 0, "b2a": 0, "del": 0, "mv": 0, "overwrite": 0, "bytes": 0}
    for r in rows:
        act = r.get("action", SKIP)
        if act == A2B:
            s["a2b"] += 1
            s["bytes"] += r["a"][0]
            s["overwrite"] += r["status"] == DIFFERENT
        elif act == B2A:
            s["b2a"] += 1
            s["bytes"] += r["b"][0]
            s["overwrite"] += r["status"] == DIFFERENT
        elif act in (DEL_A, DEL_B):
            s["del"] += 1
        elif act in (MV_A, MV_B):
            s["mv"] += 1
    return s


def move_to_trash(root, rel, stamp, src=None):
    """Sposta root/rel (o src, se gia' risolto) in root/_Datarium_Sync_Cestino/<stamp>/rel (recuperabile)."""
    src = src or os.path.join(root, rel.replace("/", os.sep))
    dst = os.path.join(root, TRASH_DIR, stamp, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(src, dst)
    return dst


def copy_verified(src, dst, verify=True, progress_cb=None):
    """Copia src -> dst su file temporaneo, poi rinomina. Con verify rilegge la
    destinazione e confronta l'hash. Mantiene la data di modifica. Ritorna (ok, errore)."""
    tmp = dst + PART_SUFFIX
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        h = _make_hasher()
        buf = bytearray(CHUNK)
        view = memoryview(buf)
        with open(src, "rb", buffering=0) as fi, open(tmp, "wb", buffering=0) as fo:
            while True:
                n = fi.readinto(buf)
                if not n:
                    break
                h.update(view[:n])
                fo.write(view[:n])
                if progress_cb:
                    progress_cb(n)
            fo.flush()
            try:
                os.fsync(fo.fileno())
            except OSError:
                pass
        if verify and hash_file(tmp) != h.hexdigest():
            os.remove(tmp)
            return False, "verifica hash fallita"
        st = os.stat(src)
        os.utime(tmp, (st.st_atime, st.st_mtime))
        os.replace(tmp, dst)
        return True, ""
    except Exception as e:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False, str(e)


# ---------------------------------------------------------------- cartelle rinominate durante la sync

class PathLost(Exception):
    """Una cartella usata dalla sincronizzazione non c'e' piu' e non e' stata ritrovata
    (spostata su un altro disco, eliminata, disco scollegato)."""

    def __init__(self, path):
        super().__init__(path)
        self.path = path


def apply_rename(path, old, new):
    """Se path e' old o sta dentro old, lo riscrive sotto new; altrimenti lo ritorna invariato."""
    np, no = os.path.normcase(path), os.path.normcase(old)
    if np == no:
        return new
    if np.startswith(no.rstrip(os.sep) + os.sep):
        return new.rstrip(os.sep) + os.sep + path[len(old.rstrip(os.sep)) + 1:]
    return path


def _dir_identity(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino) if st.st_ino else None


def _child_names(path):
    try:
        return {n.lower() for n in os.listdir(path)}
    except OSError:
        return set()


class FolderTracker:
    """Segue le cartelle rinominate (Finder / Esplora risorse) mentre la sincronizzazione lavora.

    Per ogni cartella coinvolta memorizza l'identita' (dispositivo + inode, file ID su NTFS)
    e i nomi dei file che contiene. Se una cartella sparisce la cerca nella cartella madre:
    stessa identita' oppure, sui dischi FAT/exFAT dove l'inode non e' affidabile, gli stessi
    file dentro. Trovata, tutti i percorsi successivi vengono riscritti col nome nuovo."""

    def __init__(self, roots, on_rename=None):
        self.known = {}      # normcase(percorso attuale) -> (percorso, identita', nomi figli)
        self.renames = []    # [(vecchio, nuovo)]
        self.on_rename = on_rename
        for root in roots:
            root = os.path.abspath(root)
            if not os.path.isdir(root):
                raise PathLost(root)
            # anche le cartelle sopra la radice, fino al disco: rinominare la madre di A o B non deve bloccare
            chain, d = [], root
            while True:
                chain.append(d)
                parent = os.path.dirname(d)
                if os.path.ismount(d) or parent == d:
                    break
                d = parent
            for d in reversed(chain):
                self._add(d)

    def _add(self, d):
        key = os.path.normcase(d)
        if key not in self.known:
            self.known[key] = (d, _dir_identity(d), _child_names(d))

    def remember(self, path):
        """Memorizza la cartella path (gia' risolta) e le madri non ancora note."""
        missing, d = [], path
        while os.path.normcase(d) not in self.known:
            parent = os.path.dirname(d)
            if parent == d or not os.path.isdir(d):
                return
            missing.append(d)
            d = parent
        for d in reversed(missing):
            self._add(d)

    def added(self, path):
        """path e' stato appena creato: le cartelle che lo contengono lo ricordano tra i loro
        figli, cosi' anche una cartella partita vuota resta riconoscibile se viene rinominata."""
        self.remember(os.path.dirname(path))
        d = path
        while True:
            parent = os.path.dirname(d)
            entry = self.known.get(os.path.normcase(parent))
            if parent == d or entry is None:
                return
            entry[2].add(os.path.basename(d).lower())
            d = parent

    def _apply(self, path):
        for old, new in self.renames:
            path = apply_rename(path, old, new)
        return path

    def _find(self, parent, old):
        """Cerca in parent la cartella che prima era old."""
        _, ident, kids = self.known[os.path.normcase(old)]
        cands = []
        try:
            entries = list(os.scandir(parent))
        except OSError:
            return None
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False) or os.path.normcase(e.path) in self.known:
                    continue
            except OSError:
                continue
            if ident and _dir_identity(e.path) == ident:
                return e.path
            cands.append(e.path)
        if not kids:
            return None
        scored = sorted(((len(kids & _child_names(c)) / len(kids), c) for c in cands), reverse=True)
        if scored and scored[0][0] >= 0.5 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
            return scored[0][1]
        return None

    def _ok(self, d):
        """d esiste ed e' ancora la stessa cartella (non una nuova nata col nome di quella rinominata)."""
        if not os.path.isdir(d):
            return False
        ident = self.known[os.path.normcase(d)][1]
        return not ident or _dir_identity(d) == ident

    def _check(self, d):
        """d e' una cartella nota (percorso gia' rimappato): se non c'e' piu' la ritrova."""
        if self._ok(d):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            raise PathLost(d)
        if os.path.normcase(parent) in self.known:
            self._check(parent)
            d, parent = self._apply(d), self._apply(parent)
            if self._ok(d):
                return d
        new = self._find(parent, d) if os.path.isdir(parent) else None
        if not new:
            if os.path.isdir(d):  # identita' cambiata ma nessun'altra candidata (dischi FAT): e' lei
                path, _, kids = self.known[os.path.normcase(d)]
                self.known[os.path.normcase(d)] = (path, _dir_identity(d), kids)
                return d
            raise PathLost(d)
        self.renames.append((d, new))
        old_known, self.known = self.known, {}
        for path, ident, kids in old_known.values():
            path = apply_rename(path, d, new)
            self.known[os.path.normcase(path)] = (path, ident, kids)
        if self.on_rename:
            self.on_rename(d, new)
        return new

    def resolve(self, path):
        """Percorso attuale di path, seguendo le cartelle rinominate. PathLost se una e' sparita."""
        p = self._apply(os.path.abspath(path))
        d = os.path.dirname(p)
        while os.path.normcase(d) not in self.known:
            parent = os.path.dirname(d)
            if parent == d:
                return p  # fuori dalle cartelle seguite
            d = parent
        self._check(d)
        return self._apply(p)


def _remove_empty_dirs(d, stop):
    """Rimuove d e le madri vuote, senza mai salire oltre stop."""
    stop = os.path.normcase(os.path.abspath(stop))
    d = os.path.abspath(d)
    while os.path.normcase(d) != stop and os.path.normcase(d).startswith(stop + os.sep):
        try:
            os.rmdir(d)
        except OSError:
            return
        d = os.path.dirname(d)


def execute(rows, root_a, root_b, verify=True, progress_cb=None, cancel=None, on_rename=None):
    """Esegue le azioni scelte. progress_cb(indice, totale, rel, byte_copiati_nel_blocco).
    Se durante il lavoro una cartella viene rinominata la segue e continua (on_rename(vecchio, nuovo)).
    Se una cartella sparisce davvero solleva PathLost: quanto gia' copiato resta, e un nuovo
    confronto riparte solo da cio' che manca. Ritorna la lista degli errori [(rel, messaggio)]."""
    jobs = [r for r in rows if r.get("action", SKIP) != SKIP]
    stamp = time.strftime("%Y%m%d_%H%M%S")
    failed = []
    tracker = FolderTracker([root_a, root_b], on_rename)
    for r in jobs:  # fotografa le cartelle coinvolte prima di iniziare
        for root in (root_a, root_b):
            for rel in {r["rel"], r.get("rel_b", r["rel"])}:
                tracker.remember(os.path.dirname(os.path.join(root, rel.replace("/", os.sep))))
    emptied = []  # cartelle svuotate dagli spostamenti: si puliscono alla fine
    for i, r in enumerate(jobs):
        if cancel is not None and cancel():
            break
        act, rel = r["action"], r["rel"]
        native = rel.replace("/", os.sep)
        try:
            if act in (A2B, B2A):
                src_root, dst_root = (root_a, root_b) if act == A2B else (root_b, root_a)
                src0, dst0 = os.path.join(src_root, native), os.path.join(dst_root, native)
                cb = (lambda n, i=i, rel=rel: progress_cb(i, len(jobs), rel, n)) if progress_cb else None
                for _attempt in range(3):
                    src, dst = tracker.resolve(src0), tracker.resolve(dst0)
                    trashed = (move_to_trash(tracker.resolve(dst_root), rel, stamp, src=dst)
                               if os.path.exists(dst) else None)  # vecchia versione -> cestino
                    ok, err = copy_verified(src, dst, verify=verify, progress_cb=cb)
                    if ok:
                        real = tracker.resolve(dst0)
                        if os.path.normcase(real) != os.path.normcase(dst) and not os.path.exists(real):
                            # rinominata proprio mentre si creava la cartella: quella col nome
                            # vecchio e' rinata vuota, il file va in quella vera
                            os.makedirs(os.path.dirname(real), exist_ok=True)
                            shutil.move(dst, real)
                            _remove_empty_dirs(os.path.dirname(dst), tracker.resolve(dst_root))
                        tracker.added(real)
                        break
                    if trashed:  # copia fallita: rimette a posto la vecchia versione
                        cur = tracker.resolve(dst0)
                        if not os.path.exists(cur):
                            try:
                                shutil.move(trashed, cur)
                            except OSError:
                                pass
                    if tracker.resolve(src0) == src and tracker.resolve(dst0) == dst:
                        break  # errore vero, non una cartella rinominata a meta' copia
                if not ok:
                    failed.append((rel, err))
            elif act in (MV_A, MV_B):
                # stesso file gia' presente sull'altro lato con un altro percorso: basta spostarlo
                root = root_a if act == MV_A else root_b
                frm_rel, to_rel = (r["rel"], r["rel_b"]) if act == MV_A else (r["rel_b"], r["rel"])
                frm = tracker.resolve(os.path.join(root, frm_rel.replace("/", os.sep)))
                to = tracker.resolve(os.path.join(root, to_rel.replace("/", os.sep)))
                if os.path.exists(to):
                    failed.append((to_rel, "esiste gia' un file con questo percorso"))
                else:
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    shutil.move(frm, to)
                    tracker.added(to)
                    emptied.append((os.path.dirname(frm), tracker.resolve(root)))
            elif act == DEL_A:
                move_to_trash(tracker.resolve(root_a), rel, stamp, src=tracker.resolve(os.path.join(root_a, native)))
            elif act == DEL_B:
                move_to_trash(tracker.resolve(root_b), rel, stamp, src=tracker.resolve(os.path.join(root_b, native)))
        except PathLost:
            raise
        except Exception as e:
            failed.append((rel, str(e)))
        if progress_cb and act not in (A2B, B2A):
            progress_cb(i, len(jobs), rel, 0)
    for d, root in emptied:
        _remove_empty_dirs(d, root)
    return failed


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def fmt_date(ts):
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(ts))
