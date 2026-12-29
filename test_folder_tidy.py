"""Prove di folder_tidy.py: python test_folder_tidy.py"""
import unittest
import folder_tidy as F


def foto(nome, cartella, desc, t=0, tipo="Image", **k):
    pref = "IMAGE_DESC: " if tipo == "Image" else "VIDEO_DESC: "
    return dict(old=nome, path="C:/f/" + nome, type=tipo, new=f"{tipo}/{cartella}/Nome_{nome}",
                context=pref + desc, _ai=True, t=t, **k)


def riordina(items):
    F.pair_live_photos(items)
    F.tidy(items, lambda it: it["t"], lambda n: False)


class Prove(unittest.TestCase):
    def test_live_photo_segue_la_foto(self):
        a = foto("IMG_1.JPG", "Casa/Attrezzi", "a printer on a desk")
        b = foto("IMG_1.MOV", "Cibo/Piatti", "", tipo="Video")
        c = foto("IMG_2.MOV", "Casa/Attrezzi", "a printer", tipo="Video")   # video normale
        riordina([a, b, c])
        self.assertEqual(b["new"], "Video/Casa/Attrezzi/Nome_IMG_1.MOV")
        self.assertNotIn("_live_of", c)

    def test_live_photo_da_rivedere_e_nomi_doppi(self):
        a = foto("IMG_1.JPG", "Veicoli/Auto", "a man in front of a sink")
        b = foto("IMG_1.MOV", "x/y", "", tipo="Video")
        riordina([a, b])
        self.assertEqual((a["new"], b["new"]), ("Image/Da_Rivedere/IMG_1.JPG", "Video/Da_Rivedere/IMG_1.MOV"))
        x, y = foto("A1.JPG", "Casa/Attrezzi", "a box"), foto("A2.JPG", "Casa/Attrezzi", "a box")
        z = foto("A2.MOV", "x/y", "", tipo="Video")
        x["new"] = y["new"] = "Image/Casa/Attrezzi/Scatola.JPG"
        riordina([x, y, z])
        self.assertEqual((y["new"], z["new"]), ("Image/Casa/Attrezzi/Scatola_1.JPG", "Video/Casa/Attrezzi/Scatola_1.MOV"))

    def test_documenti_d_identita(self):
        a = foto("1.JPG", "Casa/Arredamento", "a chair with a passport on it")
        s = foto("2.PNG", "Screenshot/Conversazioni", "a screenshot of a chat about a passport")
        riordina([a, s])
        self.assertEqual((F.folder(a), F.folder(s)), ("Documenti/Identità", "Screenshot/Conversazioni"))

    def test_eventi_servono_tre_scatti_e_maggioranza(self):
        a, b = foto("1.JPG", "Veicoli/Auto", "a car"), foto("2.JPG", "Casa/Bagno", "a sink", t=60)
        riordina([a, b])
        self.assertEqual(F.folder(b), "Casa/Bagno")
        g = [foto(f"{i}.JPG", "Eventi/Festa", "people", t=i) for i in range(3)] + [foto("9.JPG", "Viaggi/Roma", "people", t=9)]
        riordina(g)
        self.assertEqual(F.folder(g[3]), "Eventi/Festa")

    def test_frasi_negative_e_guardare_la_camera(self):
        self.assertFalse(F.plausible(foto("1.JPG", "Animali/Cani", "a chair. There are no people, dogs or cats.")))
        self.assertFalse(F.plausible(foto("1.JPG", "Lavoro/Attrezzi", "a man looking at the camera")))

    def test_cartelle_piccole(self):
        g = [foto(f"{i}.JPG", "Cibo/Piatti", "food", t=i * 9999) for i in range(20)]
        solo, doc = foto("90.JPG", "Arte/Opere", "a statue", t=1e9), foto("91.JPG", "Documenti/Scansioni", "a paper", t=2e9)
        shot, bev = foto("92.PNG", "Sport/Corsa", "a screenshot of a running app", t=3e9), foto("93.JPG", "Cibo/Bevande", "beer", t=4e9)
        riordina(g + [solo, doc, shot, bev])
        self.assertEqual([F.folder(x) for x in (solo, doc, shot, bev)], ["Varie", "Documenti", "Screenshot", "Cibo"])

    def test_scelte_dell_utente_intoccabili(self):
        a = foto("1.JPG", "Veicoli/Auto", "a sink"); a["_ai"] = False
        p = foto("2.JPG", "Famiglia/Persone_Identificate", "a sink", _people=["Anna"])
        riordina([a, p])
        self.assertEqual((F.folder(a), F.folder(p)), ("Veicoli/Auto", "Famiglia/Persone_Identificate"))


if __name__ == "__main__":
    unittest.main()
