import shortcuts as s
C, SH, ALT = (0x8 if s.IS_MAC else 0x4), 1, (0x10 if s.IS_MAC else 0x20000 if s.IS_WIN else 0x8)
f = s.combo_from_event
assert f("1", C) == "Mod+1" and f("KP_1", C) == "Mod+1" and f("1", 0) is None
assert f("k", C) == f("K", C) == "Mod+K" and f("K", C | SH) == "Mod+Shift+K" and f("k", SH) is None
assert f("plus", C) == f("equal", C | SH) == f("KP_Add", C) == "Mod++" and f("minus", C) == "Mod+-"
assert f("F1", 0) == "F1" and f("F13", 0) is None and f("F5", SH) == "Shift+F5"
assert f("at", C | ALT) is None and f("e", C | ALT) is None and f("Return", C) is None and f("egrave", C) is None
assert all(s.is_valid(c) for c in s.DEFAULTS.values()) and len(set(s.DEFAULTS.values())) == len(s.DEFAULTS)
assert not any(map(s.is_valid, ("", "K", "Mod+", "Mod+Shift+1", "F0", "F99", None, 3, "Mod+k")))
assert s.clean(None) == s.clean({"x": "F9"}) == s.DEFAULTS
c = s.clean({"home": "Mod+2", "help": "", "sync": "Mod+C", "hash": "Mod+2"})
assert c["home"] == "Mod+2" and c["organizer"] == "" and c["help"] == "" and c["sync"] == "Mod+7" and c["hash"] == "Mod+8"
used = [v for v in c.values() if v]; assert len(used) == len(set(used))
assert s.problem(s.DEFAULTS, "home", "Mod+C") and "Crea album" in s.problem(s.DEFAULTS, "home", "Mod+3")
assert s.problem(s.DEFAULTS, "home", "Mod+1") is None and s.problem(s.DEFAULTS, "home", "Mod+K") is None
print("OK")
