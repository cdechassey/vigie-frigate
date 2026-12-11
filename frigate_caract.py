#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Caractérisation fine humains/véhicules — CLIP zero-shot (open_clip).

State of the art (arXiv 2510.18502, 2025) : la reconnaissance fine-grained
marque/modèle passe par CLIP ViT-L/14 + prompts textuels enrichis (mini-RAG).
Même principe pour les personnes : attributs (âge, sexe, cheveux, tenue,
accessoires) via banques de prompts indépendantes, un seul forward image.

Sortie : dicts d'attributs avec confiance, fusionnés dans les profils
(frigate_profils) et affichés dans les briefs.
"""
import io
import os
import threading
import time

import numpy as np
import torch
import open_clip
from PIL import Image

DEV = "cpu"  # GPU saturé par Bonsai (12/16 Go) ; event rate faible → CPU OK
_MODÈLE = "ViT-L-14-quickgelu"  # openai weights = QuickGELU (sinon -15-20 % de précision)
_PRETRAINED = "openai"

# ── Banques de prompts (anglais = meilleur CLIP, sorties françaises) ──

MARQUES = ["Renault", "Peugeot", "Citroen", "Dacia", "Volkswagen", "Audi", "BMW",
           "Mercedes-Benz", "Opel", "Ford", "Toyota", "Skoda", "Seat", "Fiat",
           "Volvo", "Nissan", "Hyundai", "Kia", "Tesla", "Mini", "Land Rover",
           "Jeep", "Porsche", "Suzuki", "Mazda", "Honda", "Mitsubishi",
           "Alfa Romeo", "Iveco", "John Deere", "New Holland", "Case IH",
           "Kubota", "Claas", "Dethleffs", "generic"]
TYPES_V = {
    "berline": "sedan car",
    "citadine": "small city hatchback car",
    "break": "station wagon estate car",
    "SUV": "SUV sport utility vehicle",
    "coupé": "coupe sports car",
    "utilitaire": "white commercial delivery van",
    "camion": "large truck lorry",
    "tracteur": "agricultural farm tractor",
    "remorque": "towed cargo trailer",
    "moto": "motorcycle",
    "4x4": "off-road 4x4 pickup",
    "camping-car": "motorhome camper van",
}
COULEURS_V = {
    "blanc": "a white car", "noir": "a black car", "gris": "a gray car",
    "argenté": "a silver metallic car", "bleu": "a blue car",
    "bleu foncé": "a dark blue car", "rouge": "a red car",
    "vert": "a green car", "jaune": "a yellow car", "orange": "an orange car",
    "marron": "a brown car", "beige": "a beige or tan car",
}

AGES = {
    "enfant": "a young child",
    "adolescent": "a teenager",
    "jeune adulte": "a young adult in their twenties",
    "adulte": "a middle-aged adult in their thirties or forties",
    "personne âgée": "an elderly person over 65 years old",
}
SEXES = {"homme": "a man", "femme": "a woman"}
CHEVEUX = {
    "cheveux courts foncés": "a person with short dark hair",
    "cheveux courts clairs": "a person with short blond or light brown hair",
    "cheveux longs foncés": "a person with long dark hair",
    "cheveux longs clairs": "a person with long blond hair",
    "chauve ou crâne rasé": "a bald person with a shaved head",
    "cheveux gris ou blancs": "a person with gray or white hair",
    "casquette ou chapeau": "a person wearing a cap or hat covering the hair",
}
TENUES_HAUT = {
    "veste": "a person wearing a jacket",
    "manteau": "a person wearing a long winter coat",
    "sweat ou hoodie": "a person wearing a hoodie or sweatshirt",
    "t-shirt": "a person wearing a t-shirt",
    "gilet haute visibilité": "a person wearing a yellow high visibility safety vest",
    "combinaison de travail": "a person wearing work coveralls or overalls",
    "survêtement": "a person wearing a sport tracksuit",
}
COULEURS_TENUE = {
    "sombre": "wearing dark black clothing",
    "claire": "wearing light white or cream clothing",
    "grise": "wearing gray clothing",
    "bleue": "wearing blue clothing",
    "rouge": "wearing red clothing",
    "verte": "wearing green clothing",
    "jaune fluo": "wearing bright yellow fluorescent clothing",
    "orange": "wearing orange clothing",
    "brune": "wearing brown clothing",
}
ACCESSOIRES = {
    "sac à dos": "a person carrying a backpack",
    "sac en main": "a person carrying a handbag",
    "grand sac / cabas": "a person carrying a large shopping bag",
    "brouette": "a person pushing a wheelbarrow",
    "seau": "a person carrying a bucket",
    "colis / carton": "a person carrying a cardboard box or package",
    "outil": "a person carrying a tool or garden equipment",
    "chien en laisse": "a person walking a dog on a leash",
    "parapluie": "a person holding an umbrella",
    "diable / chariot": "a person pushing a hand truck or trolley",
}


class Caract:
    """Classifieur CLIP singleton — prompts encodés une fois, image 1 forward."""
    _inst = None
    _verrou = threading.Lock()

    @classmethod
    def instance(cls):
        with cls._verrou:
            if cls._inst is None:
                cls._inst = cls()
            return cls._inst

    def __init__(self):
        self.model, _, self.pre = open_clip.create_model_and_transforms(
            _MODÈLE, pretrained=_PRETRAINED, device=DEV)
        self.model.eval()
        self.tok = open_clip.get_tokenizer(_MODÈLE)

        def _enc(textes):
            with torch.no_grad():
                t = self.tok(textes).to(DEV)
                e = self.model.encode_text(t)
                e = e / e.norm(dim=-1, keepdim=True)
            return e.numpy()

        self.b_marques = None  # construit à la volée (marque × type)
        self.b_types = list(TYPES_V.values())
        self.noms_marques = MARQUES
        self.noms_types = list(TYPES_V.keys())
        self.e_types = _enc([f"a photo of a {t}" for t in self.b_types])
        self.e_couleurs = _enc(list(COULEURS_V.values()))
        self.noms_couleurs = list(COULEURS_V.keys())
        self.e_ages = _enc(list(AGES.values()))
        self.noms_ages = list(AGES.keys())
        self.e_sexes = _enc(list(SEXES.values()))
        self.noms_sexes = list(SEXES.keys())
        self.e_cheveux = _enc(list(CHEVEUX.values()))
        self.noms_cheveux = list(CHEVEUX.keys())
        self.e_tenues = _enc(list(TENUES_HAUT.values()))
        self.noms_tenues = list(TENUES_HAUT.keys())
        self.e_ctenue = _enc([f"a person {c}" for c in COULEURS_TENUE.values()])
        self.noms_ctenue = list(COULEURS_TENUE.keys())
        self.e_acc = _enc(list(ACCESSOIRES.values()))
        self.noms_acc = list(ACCESSOIRES.keys())
        self._cache = {}  # ev_id → attributs (évite le double calcul)
        self._cache_ordre = []

    def _image(self, jpeg_bytes, box=None):
        im = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
        if box:
            try:
                # crop sur la bbox Frigate (normalisée [x1,y1,x2,y2]) + marge 15 %
                w, h = im.size
                x1, y1, x2, y2 = box
                mx = 0.15 * (x2 - x1)
                my = 0.15 * (y2 - y1)
                crop = im.crop((max(0, int((x1 - mx) * w)), max(0, int((y1 - my) * h)),
                                min(w, int((x2 + mx) * w)), min(h, int((y2 + my) * h))))
                # garde-fou : bbox dégénérée ou crop vide → image entière
                cw, ch = crop.size
                if cw >= 40 and ch >= 40:
                    im = crop
                    # upscale si trop petit (CLIP préfère un sujet lisible)
                    if max(cw, ch) < 400:
                        f = 400 / max(cw, ch)
                        im = crop.resize((int(cw * f), int(ch * f)), Image.LANCZOS)
            except Exception:
                pass
        return self.pre(im).unsqueeze(0).to(DEV)

    def _embed(self, jpeg_bytes, box=None):
        with torch.no_grad():
            e = self.model.encode_image(self._image(jpeg_bytes, box))
            e = e / e.norm(dim=-1, keepdim=True)
        return e[0].numpy()

    @staticmethod
    def _top1(img_e, bank_e):
        scores = bank_e @ img_e
        i = int(np.argmax(scores))
        # softmax sur la banque (température CLIP ~100)
        p = np.exp(100.0 * (scores - scores.max()))
        p = p / p.sum()
        return i, float(p[i])

    @staticmethod
    def _top2(img_e, bank_e):
        scores = bank_e @ img_e
        ordre = np.argsort(-scores)[:2]
        p = np.exp(100.0 * (scores - scores.max()))
        p = p / p.sum()
        return [(int(i), float(p[i])) for i in ordre]

    def voiture(self, jpeg_bytes, ev_id=None, box=None):
        if ev_id and ev_id in self._cache:
            return self._cache[ev_id]["vehicule"]
        e = self._embed(jpeg_bytes, box)
        # ÉTAGE 1 : TYPE seul (banque courte, robuste)
        i_t, conf_t = self._top1(e, self.e_types)
        type_final = self.noms_types[i_t]
        # ÉTAGE 2 : MARQUE conditionnée au type (prompt spécifique, banque courte)
        couples = [f"a photo of a {m} {TYPES_V[type_final]}"
                   for m in self.noms_marques]
        e_mt = self._enc_txt(couples)
        i_m, conf_m = self._top1(e, e_mt)
        marque = self.noms_marques[i_m] if conf_m >= 0.22 else None
        i_c, conf_c = self._top1(e, self.e_couleurs)
        out = {"marque": marque, "type": type_final,
               "conf_marque": round(conf_m, 2), "conf_type": round(conf_t, 2),
               "couleur": self.noms_couleurs[i_c],
               "conf_couleur": round(conf_c, 2)}
        if ev_id:
            self._stocke(ev_id, "vehicule", out)
        return out

    def _enc_txt(self, textes):
        with torch.no_grad():
            t = self.tok(textes).to(DEV)
            e = self.model.encode_text(t)
            e = e / e.norm(dim=-1, keepdim=True)
        return e.numpy()

    def personne(self, jpeg_bytes, ev_id=None, box=None):
        if ev_id and ev_id in self._cache:
            return self._cache[ev_id]["personne"]
        e = self._embed(jpeg_bytes, box)
        i_a, conf_a = self._top1(e, self.e_ages)
        i_s, conf_s = self._top1(e, self.e_sexes)
        i_ch, conf_ch = self._top1(e, self.e_cheveux)
        i_t, conf_t = self._top1(e, self.e_tenues)
        i_ct, conf_ct = self._top1(e, self.e_ctenue)
        accs = self._top2(e, self.e_acc)
        accs = [(self.noms_acc[i], round(c, 2)) for i, c in accs if c > 0.15]
        out = {"age": self.noms_ages[i_a] if conf_a >= 0.25 else None,
               "conf_age": round(conf_a, 2),
               "sexe": self.noms_sexes[i_s] if conf_s >= 0.7 else None,
               "conf_sexe": round(conf_s, 2),
               "cheveux": self.noms_cheveux[i_ch] if conf_ch >= 0.25 else None,
               "conf_cheveux": round(conf_ch, 2),
               "tenue_haut": self.noms_tenues[i_t] if conf_t >= 0.25 else None,
               "conf_tenue": round(conf_t, 2),
               "couleur_tenue": self.noms_ctenue[i_ct] if conf_ct >= 0.25 else None,
               "conf_couleur": round(conf_ct, 2),
               "accessoires": accs}
        if ev_id:
            self._stocke(ev_id, "personne", out)
        return out

    def _stocke(self, ev_id, cle, out):
        self._cache[ev_id] = {**self._cache.get(ev_id, {}), cle: out}
        self._cache_ordre.append(ev_id)
        if len(self._cache_ordre) > 200:  # borne mémoire
            vieux = self._cache_ordre[:100]
            for v in vieux:
                self._cache.pop(v, None)
            self._cache_ordre = self._cache_ordre[100:]


def ligne_brief(attribs, label):
    """Ligne compacte pour le brief Telegram."""
    if label == "car":
        m = attribs.get("marque", "?")
        t = attribs.get("type", "?")
        c = attribs.get("couleur", "?")
        conf = int((attribs.get("conf_marque", 0)) * 100)
        return f"🔎 Analyse : {m} · {t} · {c} ({conf} %)"
    sex = attribs.get("sexe", "?")
    age = attribs.get("age", "?")
    tenue = attribs.get("tenue_haut", "?")
    ct = attribs.get("couleur_tenue", "?")
    ch = attribs.get("cheveux", "?")
    accs = ", ".join(a for a, _ in attribs.get("accessoires", [])[:2])
    acc = f" · {accs}" if accs else ""
    return (f"🔎 Analyse : {sex} · {age} · {tenue} {ct} · {ch}{acc}")


if __name__ == "__main__":
    import sys
    import json
    import urllib.request
    label = sys.argv[1] if len(sys.argv) > 1 else "car"
    evs = json.load(urllib.request.urlopen(
        "http://127.0.0.1:5000/api/events?label=" + label + "&limit=1"))
    snap = urllib.request.urlopen(
        f"http://127.0.0.1:5000/api/events/{evs[0]['id']}/snapshot.jpg",
        timeout=15).read()
    t0 = time.time()
    inst = Caract.instance()
    t_charg = time.time() - t0
    t0 = time.time()
    r = inst.voiture(snap, evs[0]["id"]) if label == "car" else inst.personne(snap, evs[0]["id"])
    print(f"chargement: {t_charg:.1f}s | inférence: {time.time()-t0:.2f}s")
    print(json.dumps(r, ensure_ascii=False, indent=1))
    print(ligne_brief(r, label))
