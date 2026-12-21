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
"""L'EXTRACTION — d'une requête de la session à un fichier CSV.

La boucle agentique ne garde aucune ligne : un résultat n'y vit que le temps
d'être validé, plafonné (200 lignes rapatriées, 50 montrées à Copilot). Pour
SORTIR des données, on ne passe donc pas par Copilot : on rejoue la requête
— celle qu'il a rédigée, relue et au besoin retouchée — directement contre
l'instance, en entier, et l'on verse les lignes dans un fichier.

    Copilot rédige la requête  →  tu la relis  →  l'outil l'exécute en entier
                                                  et écrit le CSV sur TON poste

Rien de ce qui est extrait ne part chez Copilot, ni dans le dossier de la
session : le journal n'en retient que la requête, le fichier et le nombre de
lignes.

Les garde-fous sont ceux de la boucle : garde de lecture seule, périmètre,
transaction annulée. Le CSV est fait pour Excel en français : séparateur
« ; », UTF-8 avec BOM, dates ISO, décimales au point.
"""

from __future__ import annotations

import csv
import datetime as _dt
import decimal
import os
import threading
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

from . import garde_sql
from .sqlserver import Resultat

SEPARATEUR = ";"
ENCODAGE = "utf-8-sig"          # le BOM : Excel y reconnaît l'UTF-8


def valeur_csv(v: Any) -> str:
    """Une cellule, écrite sans perte : rien n'est tronqué ni arrondi."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, str):
        return v
    if isinstance(v, decimal.Decimal):
        return format(v, "f")
    if isinstance(v, _dt.datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, (_dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "0x" + bytes(v).hex()
    return str(v)


def _ecrivain(f):
    return csv.writer(f, delimiter=SEPARATEUR, quoting=csv.QUOTE_MINIMAL,
                      lineterminator="\r\n")


def ecrire_csv(chemin: Path, colonnes: Sequence, lignes: Iterable) -> int:
    """Écrit des lignes DÉJÀ en mémoire (le résultat affiché). Rend leur
    nombre."""
    chemin = Path(chemin)
    n = 0
    with open(chemin, "w", encoding=ENCODAGE, newline="") as f:
        e = _ecrivain(f)
        e.writerow(list(colonnes))
        for l in lignes:
            e.writerow([valeur_csv(v) for v in l])
            n += 1
    return n


def requetes(session) -> list[dict]:
    """Les requêtes EXÉCUTÉES de la session, lues dans son journal — la plus
    récente d'abord. Chacune : `id, t, nature, base, sql, params, motif,
    lignes, tronque, erreur`."""
    actions, executions, vues = {}, {}, {}
    for ev in session.lire_journal():
        ident = ev.get("id")
        if not ident:
            continue
        genre = ev.get("type")
        if genre == "action":
            actions[ident] = ev
        elif genre == "execution":
            executions[ident] = ev
        elif genre == "validation_requete" and ev.get("ok") and ev.get("sql"):
            vues[ident] = ev
    out = []
    for ident, ev in vues.items():
        action = (actions.get(ident) or {}).get("action") or {}
        ex = executions.get(ident) or {}
        out.append({
            "id": ident, "t": ev.get("t") or "",
            "nature": str(action.get("action") or "sql").lower(),
            "base": ev.get("base") or "", "sql": ev["sql"],
            "params": list(ev.get("params") or ()),
            "motif": str(action.get("motif") or ""),
            "lignes": ex.get("lignes"), "tronque": bool(ex.get("tronque")),
            "erreur": str(ex.get("erreur") or "")})
    out.sort(key=lambda r: r["id"], reverse=True)
    return out


def controler(sql: str, base: str, perimetre: Sequence[str]) -> tuple[str, str]:
    """Garde et périmètre. Rend `(sql à exécuter, refus)` — refus vide si bon."""
    verdict = garde_sql.analyser(sql)
    if not verdict:
        return "", f"refusée par la garde de lecture seule : {verdict.motif}"
    if base and base.lower() not in {b.lower() for b in perimetre}:
        return "", (f"la base « {base} » n'est pas dans le périmètre de la "
                    "session")
    return verdict.sql, ""


def vers_csv(executeur, sql: str, base: str, params: Sequence, chemin: Path,
             perimetre: Sequence[str] = (), max_lignes: int = 0,
             coupe: Optional[threading.Event] = None,
             progres: Optional[Callable[[int], None]] = None) -> Resultat:
    """Exécute `sql` en entier et verse ses lignes dans `chemin`.

    Le fichier est écrit à côté, puis mis en place seulement si l'extraction
    aboutit : une extraction interrompue ou en erreur ne laisse pas un CSV
    incomplet qu'on prendrait pour le bon. Rend un `Resultat` : `nombre`
    lignes écrites, `tronque` si le plafond a coupé, `erreur` sinon.
    """
    propre, refus = controler(sql, base, perimetre)
    if refus:
        return Resultat(erreur=refus)
    chemin = Path(chemin)
    provisoire = chemin.with_name(chemin.name + ".tmp")
    etat = {"n": 0, "entete": False}
    try:
        with open(provisoire, "w", encoding=ENCODAGE, newline="") as f:
            ecrivain = _ecrivain(f)

            def sur_lot(colonnes: list, lignes: list) -> None:
                if not etat["entete"]:
                    ecrivain.writerow(colonnes)
                    etat["entete"] = True
                if not lignes:
                    return
                ecrivain.writerows([valeur_csv(v) for v in l] for l in lignes)
                etat["n"] += len(lignes)
                if progres:
                    progres(etat["n"])

            res = executeur.verser(propre, base, list(params), sur_lot,
                                   max_lignes=max_lignes, coupe=coupe)
    except OSError as e:
        _oter(provisoire)
        return Resultat(erreur=f"écriture impossible : {e}")
    if res.erreur:
        _oter(provisoire)
        return res
    try:
        os.replace(provisoire, chemin)
    except OSError as e:
        _oter(provisoire)
        return Resultat(erreur=f"le fichier n'a pas pu être mis en place "
                               f"(ouvert dans Excel ?) : {e}")
    return res


def _oter(chemin: Path) -> None:
    try:
        chemin.unlink()
    except OSError:
        pass


__all__ = ["requetes", "controler", "vers_csv", "ecrire_csv", "valeur_csv",
           "SEPARATEUR", "ENCODAGE"]
