# ============================================================================
# InspectDB — cartographie fonctionnelle d'une instance SQL Server
# Copyright (c) 2026 Gauthier Sornet
#
# Distribué sous Business Source License 1.1 — voir le fichier LICENSE.
# Usage libre pour un établissement de santé, pour son propre fonctionnement.
# Toute prestation, intégration ou revente par un tiers requiert une licence
# commerciale : gauthier.sornet@gmail.com
# Bascule automatique sous AGPL-3.0 le 2030-08-24.
# ============================================================================
"""L'ÉCHANGE — exporter et importer les connaissances acquises sur une instance.

Ce que Copilot a établi sur une instance vit dans le dossier de celle-ci, sur
UN poste. Pour qu'un collègue ne reparte pas de zéro, ces connaissances se
mettent en PAQUET — un seul fichier `.zip` :

    manifeste.json       ce que contient le paquet, d'où et de quand il vient
    connaissances.json   la mémoire : structure, liens, notes, recettes,
                         vision d'ensemble, registre des sessions
    contexte.txt         ce que l'utilisateur savait de l'instance
    structure/*.md       la même structure, lisible sans l'outil (pour
                         l'humain : l'import ne les relit pas)

**Ce qui n'y entre PAS** : la trace des sessions (leurs journaux portent ce
qui a été montré à Copilot), les sauvegardes, et ce qui sert à se connecter —
ni compte, ni mot de passe, ni coffre. Le paquet porte en revanche le NOM de
l'instance (son libellé au coffre) et le nom que le serveur se donne lui-même,
relevé au catalogue : il décrit une structure, il ne se remet qu'à qui a le
droit de la connaître.

À l'IMPORT, trois façons :

    fusion          on ajoute ce que le paquet apporte de neuf ; en cas de
                    désaccord, ce que la mémoire d'ici savait est gardé
    fusion_paquet   pareil, mais le paquet l'emporte en cas de désaccord
    remplacer       la mémoire d'ici est remplacée par celle du paquet

La mémoire est sauvegardée avant d'être touchée, et chaque recette du paquet
repasse la garde de lecture seule.

    python -m inspectdb.echange exporter <instance> -o paquet.zip
    python -m inspectdb.echange voir paquet.zip
    python -m inspectdb.echange importer paquet.zip <instance> --mode fusion
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Optional

from . import instance as instances
from . import session as ss
from . import structure

FORMAT = "inspectdb-connaissances/1"
MANIFESTE = "manifeste.json"
MEMOIRE = "connaissances.json"
CONTEXTE = "contexte.txt"
MODES = {"fusion": "fusionner — en cas de désaccord, garder ce qui est ici",
         "fusion_paquet": "fusionner — en cas de désaccord, prendre le "
                          "paquet",
         "remplacer": "remplacer la mémoire d'ici par celle du paquet"}
# Un paquet vient d'ailleurs : on ne déplie pas n'importe quoi en mémoire.
TAILLE_MAX = 300 * 1024 * 1024


class PaquetIllisible(Exception):
    """Le fichier n'est pas un paquet de connaissances InspectDB."""


def _compter(doc: dict) -> dict:
    bases = doc.get("bases") or {}
    explorees = [b for b in bases.values()
                 if isinstance(b, dict) and b.get("releves")]
    tables = [t for b in bases.values() if isinstance(b, dict)
              for s in (b.get("schemas") or {}).values()
              for t in (s.get("tables") or {}).values()]
    liens = doc.get("liens") or []
    return {"bases_explorees": len(explorees), "tables": len(tables),
            "tables_decrites": sum(1 for t in tables
                                   if t.get("description")),
            "liens": len(liens),
            "liens_inter_base": sum(1 for l in liens
                                    if l.get("inter_base")),
            "notes": len(doc.get("notes") or ()),
            "recettes": len(doc.get("recettes") or ()),
            "sessions": len(doc.get("sessions") or ())}


def resume(manifeste: dict) -> str:
    """Le contenu d'un paquet, en une phrase."""
    c = manifeste.get("contenu") or {}
    return (f"« {manifeste.get('libelle') or '?'} », exporté le "
            f"{str(manifeste.get('exporte_le') or '?').replace('T', ' ')} — "
            f"{c.get('bases_explorees', 0)} base(s) explorée(s), "
            f"{c.get('tables_decrites', 0)}/{c.get('tables', 0)} table(s) "
            f"décrite(s), {c.get('liens', 0)} lien(s) dont "
            f"{c.get('liens_inter_base', 0)} entre bases, "
            f"{c.get('notes', 0)} note(s), {c.get('recettes', 0)} "
            f"recette(s), {c.get('sessions', 0)} session(s)")


def exporter(inst: instances.Instance, chemin: Path,
             libelle: str = "") -> dict:
    """Met en paquet les connaissances de l'instance. Rend le manifeste."""
    doc = inst.descripteur.exporter()
    compte = _compter(doc)
    if not (compte["bases_explorees"] or compte["notes"]
            or compte["recettes"]):
        raise PaquetIllisible("cette instance n'a encore aucune connaissance "
                              "à exporter")
    manifeste = {"format": FORMAT, "exporte_le": ss.horodatage(),
                 "libelle": libelle or inst.nom, "contenu": compte}
    chemin = Path(chemin)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    provisoire = chemin.with_name(chemin.name + ".tmp")
    try:
        with zipfile.ZipFile(provisoire, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(MANIFESTE, json.dumps(manifeste, ensure_ascii=False,
                                             indent=1))
            z.writestr(MEMOIRE, json.dumps(doc, ensure_ascii=False, indent=1))
            z.writestr(CONTEXTE, inst.contexte)
            explorees = [b for b, base in doc["bases"].items()
                         if base.get("releves")]
            z.writestr("structure/" + structure.INDEX,
                       structure.page_instance(doc))
            for base, fichier in structure.fichiers(explorees).items():
                z.writestr("structure/" + fichier,
                           structure.page_base(doc, base))
        os.replace(provisoire, chemin)
    finally:
        if provisoire.exists():
            try:
                provisoire.unlink()
            except OSError:
                pass
    return manifeste


def lire(chemin: Path) -> tuple[dict, dict, str]:
    """Ouvre un paquet : `(manifeste, mémoire, contexte)`. Ne lit que ses
    trois membres connus, en mémoire — rien n'est déplié sur le disque."""
    try:
        with zipfile.ZipFile(chemin) as z:
            noms = set(z.namelist())
            if MANIFESTE not in noms or MEMOIRE not in noms:
                raise PaquetIllisible("ce fichier n'est pas un paquet de "
                                      "connaissances InspectDB")
            if sum(i.file_size for i in z.infolist()) > TAILLE_MAX:
                raise PaquetIllisible("paquet trop volumineux")
            manifeste = json.loads(z.read(MANIFESTE).decode("utf-8"))
            doc = json.loads(z.read(MEMOIRE).decode("utf-8"))
            contexte = (z.read(CONTEXTE).decode("utf-8").strip()
                        if CONTEXTE in noms else "")
    except PaquetIllisible:
        raise
    except (OSError, ValueError, zipfile.BadZipFile, KeyError) as e:
        raise PaquetIllisible(f"paquet illisible : {type(e).__name__}") \
            from None
    if not isinstance(manifeste, dict) \
            or manifeste.get("format") != FORMAT:
        raise PaquetIllisible(
            "format de paquet inconnu : "
            f"{manifeste.get('format') if isinstance(manifeste, dict) else '?'}")
    if not isinstance(doc, dict) or not isinstance(doc.get("bases"), dict):
        raise PaquetIllisible("le paquet ne contient pas de mémoire lisible")
    return manifeste, doc, contexte


def importer(inst: instances.Instance, chemin: Path,
             mode: str = "fusion") -> list[str]:
    """Verse un paquet dans la mémoire de l'instance. Rend le bilan, en
    phrases. La mémoire d'avant est sauvegardée (`sauvegardes/`)."""
    if mode not in MODES:
        raise ValueError(f"mode d'import inconnu : {mode}")
    manifeste, doc, contexte = lire(chemin)
    d = inst.descripteur
    copie = inst.sauvegarder()
    with d.verrou:
        if mode == "remplacer":
            # Tout est remplacé, sauf le registre des sessions faites ICI :
            # leurs dossiers sont toujours là, elles restent reprenables.
            ici = [s for s in d.d["sessions"] if not s.get("importee")]
            d.d = d._neuf()
            d.d["sessions"] = ici
        bilan = d.fusionner(
            doc, "paquet" if mode == "fusion_paquet" else "ici")
        d.enregistrer()               # … et reverse les fichiers de structure
    if contexte and not inst.contexte:
        inst.contexte = contexte
    dit = [f"Paquet {resume(manifeste)}.",
           f"Import : {MODES[mode]}.",
           (f"Apporté : {bilan['bases']} base(s), {bilan['tables']} "
            f"table(s), {bilan['colonnes']} colonne(s), "
            f"{bilan['descriptions']} description(s), {bilan['liens']} "
            f"lien(s), {bilan['notes']} note(s), {bilan['recettes']} "
            f"recette(s), {bilan['sessions']} session(s) passée(s).")]
    if bilan["rejets"]:
        dit.append(f"Écarté ({len(bilan['rejets'])}) : "
                   + " ; ".join(bilan["rejets"][:8])
                   + (" …" if len(bilan["rejets"]) > 8 else ""))
    if copie is not None:
        dit.append(f"Mémoire d'avant gardée : {copie.name} (dossier "
                   "« sauvegardes »).")
    inst.journal("import", fichier=str(chemin), mode=mode,
                 paquet=manifeste.get("libelle"),
                 exporte_le=manifeste.get("exporte_le"),
                 bilan={k: v for k, v in bilan.items() if k != "rejets"},
                 rejets=len(bilan["rejets"]))
    return dit


def _instance(nom: str, racine: Path, creer: bool) -> instances.Instance:
    dossier = Path(racine) / ss.nom_valide(nom)
    if not creer and not dossier.is_dir():
        raise PaquetIllisible(
            f"aucune instance « {nom} » dans {racine} — connues : "
            + (", ".join(instances.lister(racine)) or "aucune"))
    return instances.Instance(dossier)


def main(argv: Optional[list] = None) -> int:
    import argparse
    p = argparse.ArgumentParser(
        prog="python -m inspectdb.echange",
        description="Exporter et importer les connaissances acquises sur "
                    "une instance (un paquet .zip).")
    p.add_argument("--racine", default=str(instances.RACINE_DEFAUT),
                   help="le dossier des instances")
    sous = p.add_subparsers(dest="commande", required=True)
    e = sous.add_parser("exporter", help="met une instance en paquet")
    e.add_argument("instance", help="le nom de son dossier")
    e.add_argument("-o", "--sortie", help="le fichier .zip à écrire")
    v = sous.add_parser("voir", help="dit ce que contient un paquet")
    v.add_argument("paquet")
    i = sous.add_parser("importer", help="verse un paquet dans une instance")
    i.add_argument("paquet")
    i.add_argument("instance", help="le nom de son dossier (créé au besoin)")
    i.add_argument("--mode", choices=list(MODES), default="fusion")
    a = p.parse_args(argv)
    try:
        if a.commande == "exporter":
            inst = _instance(a.instance, Path(a.racine), creer=False)
            sortie = Path(a.sortie or f"{inst.nom}_connaissances.zip")
            print(f"{sortie} — {resume(exporter(inst, sortie))}")
        elif a.commande == "voir":
            print(resume(lire(Path(a.paquet))[0]))
        else:
            inst = _instance(a.instance, Path(a.racine), creer=True)
            print("\n".join(importer(inst, Path(a.paquet), a.mode)))
    except (PaquetIllisible, ValueError, OSError) as x:
        print(f"échec : {x}")
        return 1
    return 0


__all__ = ["exporter", "importer", "lire", "resume", "PaquetIllisible",
           "MODES", "FORMAT"]

if __name__ == "__main__":
    raise SystemExit(main())
