"""
Scorciatoie da tastiera personalizzabili.

Una combinazione e' un testo: "Mod+1", "Mod+Shift+K", "F1". "Mod" e' Ctrl su Windows/Linux e
Cmd su Mac. Un solo gestore <KeyPress> traduce il tasto premuto e cerca l'azione: cosi' cambiare
una scorciatoia non richiede di togliere e rimettere i bind.
"""
import platform

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"

# (azione, etichetta, combinazione iniziale). Le prime otto seguono l'ordine del menu laterale.
ACTIONS = [
    ("home", "Home", "Mod+1"),
    ("organizer", "Riordina cartella", "Mod+2"),
    ("album", "Crea album", "Mod+3"),
    ("cull", "Scegli le foto", "Mod+4"),
    ("people", "Persone", "Mod+5"),
    ("offload", "Copia sicura", "Mod+6"),
    ("sync", "Sincronizza dischi", "Mod+7"),
    ("hash", "Verifica file", "Mod+8"),
    ("settings", "Impostazioni", "Mod+,"),
    ("zoom_in", "Ingrandisci testo e interfaccia", "Mod++"),
    ("zoom_out", "Riduci testo e interfaccia", "Mod+-"),
    ("zoom_reset", "Torna alla dimensione 100%", "Mod+0"),
    ("help", "Guida rapida", "F1"),
]
LABELS = {a: label for a, label, _ in ACTIONS}
DEFAULTS = {a: combo for a, _, combo in ACTIONS}

# Copia, incolla, taglia, seleziona tutto, annulla/ripeti nei campi di testo; Cmd+Q/W/H/M su Mac.
RESERVED = {"Mod+" + k for k in "ACVXYZ"} | ({"Mod+" + k for k in "QWHM"} if IS_MAC else set())

_SYMBOLS = {"plus": "+", "equal": "+", "KP_Add": "+", "minus": "-", "KP_Subtract": "-", "comma": ",", "period": "."}
_MODIFIER_KEYS = ("Control", "Shift", "Alt", "Meta", "Command", "Option", "Super", "Win", "Caps_Lock", "Num_Lock",
                  "ISO_Level3_Shift", "Mode_switch")


def is_modifier(keysym):
    return keysym.startswith(_MODIFIER_KEYS)


def combo_from_event(keysym, state):
    """Combinazione premuta, oppure None se non puo' essere una scorciatoia."""
    state = int(state) if isinstance(state, int) else 0
    mod = bool(state & (0x8 if IS_MAC else 0x4))
    shift = bool(state & 0x1)
    alt = bool(state & (0x10 if IS_MAC else 0x20000 if IS_WIN else 0x8))
    if alt:      # AltGr e' Ctrl+Alt: serve per scrivere @ # [ ], non va mai intercettato
        return None
    if len(keysym) in (2, 3) and keysym[0] == "F" and keysym[1:].isdigit() and 1 <= int(keysym[1:]) <= 12:
        return ("Mod+" if mod else "") + ("Shift+" if shift else "") + keysym
    if not mod:
        return None
    if len(keysym) == 1 and keysym.isascii() and keysym.isalpha():
        return "Mod+" + ("Shift+" if shift else "") + keysym.upper()
    if keysym.startswith("KP_") and keysym[3:].isdigit():
        keysym = keysym[3:]
    if len(keysym) == 1 and keysym.isdigit():
        return "Mod+" + keysym
    if keysym in _SYMBOLS:      # Shift serve solo a scrivere il simbolo: non conta
        return "Mod+" + _SYMBOLS[keysym]
    return None


def is_valid(combo):
    if not isinstance(combo, str):
        return False
    rest = combo
    mod = rest.startswith("Mod+")
    if mod:
        rest = rest[4:]
    shift = rest.startswith("Shift+")
    if shift:
        rest = rest[6:]
    if rest.startswith("F") and rest[1:].isdigit():
        return 1 <= int(rest[1:]) <= 12
    if not mod or len(rest) != 1 or not rest.isascii():
        return False
    return (rest.isalpha() and rest.isupper()) or (not shift and (rest.isdigit() or rest in "+-,."))


def display(combo):
    if not combo:
        return "Nessuna"
    return combo.replace("Mod+", "Cmd + " if IS_MAC else "Ctrl + ", 1).replace("Shift+", "Maiusc + ", 1)


def clean(saved):
    """Unisce le scelte salvate a quelle iniziali, scartando valori rovinati, riservati o doppi."""
    saved = saved if isinstance(saved, dict) else {}
    chosen, used = {}, set()
    for action, _, _ in ACTIONS:                    # prima le scelte dell'utente
        if action in saved:
            combo = saved[action]
            if combo == "":
                chosen[action] = ""
            elif is_valid(combo) and combo not in RESERVED and combo not in used:
                chosen[action] = combo
                used.add(combo)
    for action, _, default in ACTIONS:              # poi le iniziali rimaste libere
        if action not in chosen:
            chosen[action] = "" if default in used else default
            used.add(chosen[action])
    return {a: chosen[a] for a, _, _ in ACTIONS}


def problem(combos, action, combo):
    """Perche' la combinazione non va bene (testo per l'utente), oppure None."""
    if combo in RESERVED:
        return f"{display(combo)} serve già al computer (per esempio copia e incolla). Scegline un'altra."
    for other, c in combos.items():
        if other != action and c == combo:
            return f"{display(combo)} è già usata per «{LABELS[other]}». Scegline un'altra."
    return None
