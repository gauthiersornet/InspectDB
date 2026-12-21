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
"""La STRUCTURE, versée en fichiers — un par base, lisible sans l'outil.

La mémoire d'une instance tient dans un seul JSON (`descripteur.json`) :
complet, mais fait pour l'outil. À chaque fois qu'elle est enregistrée, la
structure de chaque base EXPLORÉE est aussi versée dans le dossier de
l'instance, en Markdown :

    instances/<instance>/structure/
        _instance.md    la vue d'ensemble : les bases, les liens ENTRE bases,
                        les notes de fonctionnement, les recettes, les sessions
        <BASE>.md       une base : ses schémas, ses tables, leurs colonnes,
                        leurs clés, leurs liens, ce qui a été noté sur elle

Ces fichiers sont DÉRIVÉS : réécrits quand la mémoire change, jamais relus.
Les corriger à la main ne sert à rien — c'est la mémoire qu'on enrichit. Un
fichier dont le contenu n'a pas bougé n'est pas réécrit.

    python -m inspectdb.structure <descripteur.json> -o <dossier>
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .descripteur import phrase_lien, qualifie
from .disque import ecrire_atomique

INDEX = "_instance.md"
AVIS = ("Fichier tenu par InspectDB d'après la mémoire de l'instance : il est "
        "réécrit quand elle change, ne le corrige pas à la main.")
_RELATIONS = ("fk_declaree", "fk_implicite")


_RESERVES = re.compile(r"(?i)^(con|prn|aux|nul|com\d|lpt\d)$")
# Ce qui a été écrit en dernier, par fichier : évite de relire le disque à
# chaque enregistrement de la mémoire pour constater que rien n'a bougé.
_ecrit: dict[str, int] = {}


def nom_fichier(base: str) -> str:
    """Le nom de fichier d'une base (sans extension)."""
    propre = re.sub(r"[^\w.\-]+", "_", base or "", flags=re.U).strip("._")
    propre = (propre or "base")[:80]
    return "base_" + propre if _RESERVES.match(propre) else propre


def fichiers(bases) -> dict[str, str]:
    """Le fichier de chaque base. Deux bases dont les noms ne diffèrent que
    par la casse ou la ponctuation ne s'écrasent pas : la seconde est
    numérotée."""
    pris: set[str] = {INDEX.lower()}
    out = {}
    for b in sorted(bases):
        nom, n = nom_fichier(b), 1
        while f"{nom}.md".lower() in pris:
            n += 1
            nom = f"{nom_fichier(b)}_{n}"
        pris.add(f"{nom}.md".lower())
        out[b] = f"{nom}.md"
    return out


def _c(v: Any) -> str:
    """Une cellule de tableau Markdown : une ligne, sans barre nue."""
    return " ".join(str("" if v is None else v).split()).replace("|", "\\|")


def _valeur(v: Any) -> str:
    """Un champ libre consigné par Copilot — texte, liste ou dictionnaire."""
    if isinstance(v, dict):
        return " ; ".join(f"{k} = {_valeur(x)}" for k, x in v.items())
    if isinstance(v, (list, tuple)):
        return ", ".join(_valeur(x) for x in v)
    return "" if v is None else str(v)


def _dit(objet: dict) -> str:
    """Ce qu'on sait d'une colonne, en une cellule."""
    morceaux = [_valeur(objet.get("description")
                        or objet.get("description_catalogue"))]
    for cle, libelle in (("semantique", "sémantique"), ("valeurs", "valeurs"),
                         ("unite", "unité"), ("remarques", "remarque")):
        if objet.get(cle):
            morceaux.append(f"{libelle} : {_valeur(objet[cle])}")
    if objet.get("sensible"):
        morceaux.append("donnée sensible")
    return " — ".join(m for m in morceaux if m)


def _tableau(entetes: list[str], lignes: list[list]) -> list[str]:
    out = ["| " + " | ".join(entetes) + " |",
           "|" + "|".join("---" for _ in entetes) + "|"]
    out += ["| " + " | ".join(_c(v) for v in l) + " |" for l in lignes]
    return out


def _meme(a: Any, b: Any) -> bool:
    return str(a or "").lower() == str(b or "").lower()


def _lien(l: dict) -> str:
    """Un lien, en une puce : la phrase, puis ce qui le fonde."""
    texte = f"- {phrase_lien(l).strip()}"
    if l.get("justification"):
        texte += f" — {_c(l['justification'])}"
    if l.get("preuves") and l.get("origine") != "catalogue":
        texte += f" (preuves : {', '.join(l['preuves'])})"
    return texte


def _notes_de(doc: dict, base: str) -> list[dict]:
    bas = base.lower()
    return [n for n in doc.get("notes") or ()
            if any(o.lower() == bas or o.lower().startswith(bas + ".")
                   for o in n.get("objets") or ())]


# ----------------------------------------------------------------------
# Une base
# ----------------------------------------------------------------------
def page_base(doc: dict, nom: str) -> str:
    base = doc["bases"][nom]
    serveur = (doc.get("instance") or {}).get("serveur")
    liens = [l for l in doc.get("liens") or ()
             if _meme(l["source"].get("base"), nom)
             or _meme(l["cible"].get("base"), nom)]
    # Les liens de chaque table : ceux dont elle est l'un des deux bouts.
    par_table: dict[tuple, list] = {}
    for l in liens:
        if l.get("type") in ("dependance", "synonyme"):
            continue
        bouts = {(str(e.get("schema") or "").lower(),
                  str(e.get("objet") or "").lower())
                 for e in (l["source"], l["cible"])
                 if _meme(e.get("base"), nom)}
        for cle in bouts:                  # une table liée à elle-même : 1 fois
            par_table.setdefault(cle, []).append(l)

    tables = [(s, t, table) for s, schema in base["schemas"].items()
              for t, table in schema["tables"].items()]
    decrites = sum(1 for _s, _t, table in tables if table.get("description"))
    inter = [l for l in liens if l.get("inter_base")]

    out = [f"# {nom}", "",
           f"> Structure de la base `{nom}`"
           + (f", instance `{serveur}`" if serveur else "") + f". {AVIS}", ""]
    for cle in ("description", "role", "remarques"):
        if base.get(cle):
            out += [_valeur(base[cle]).strip(), ""]
    faits = [f"domaine : {base['domaine']}" if base.get("domaine") else "",
             f"état : {base['etat']}" if base.get("etat") else "",
             f"collation : {base['collation']}" if base.get("collation")
             else ""]
    if any(faits):
        out += [" · ".join(f for f in faits if f), ""]
    out += [f"**{len(tables)}** table(s) et vue(s), dont **{decrites}** "
            f"décrite(s) · **{len(liens)}** lien(s), dont **{len(inter)}** "
            "avec une autre base.", "",
            "Relevés de catalogue faits : " + (", ".join(
                f"{vue} ({'complet' if r.get('complet') else 'partiel'})"
                for vue, r in sorted(base["releves"].items())) or "aucun")
            + ".", ""]

    for s, schema in sorted(base["schemas"].items()):
        out += [f"## Schéma `{s}`", ""]
        for cle in ("description", "remarques"):
            if schema.get(cle):
                out += [_valeur(schema[cle]).strip(), ""]
        objets = sorted(schema["tables"].items())
        if objets:
            out += _tableau(
                ["Objet", "Type", "Lignes", "Colonnes", "Rôle", "Domaine",
                 "Description"],
                [[t, table.get("type"), table.get("lignes"),
                  len(table["colonnes"]) or table.get("nb_colonnes"),
                  table.get("role"), table.get("domaine"),
                  table.get("description")
                  or table.get("description_catalogue")]
                 for t, table in objets]) + [""]
        for t, table in objets:
            liens_t = par_table.get((s.lower(), t.lower()), [])
            if not (table["colonnes"] or liens_t or table.get("description")
                    or table.get("remarques")):
                continue          # rien de plus que la ligne du tableau
            out += _page_table(s, t, table, liens_t)
        if schema.get("routines"):
            out += ["**Vues et routines relevées** : " + ", ".join(
                f"`{n}`" + (f" ({r['type']})" if r.get("type") else "")
                for n, r in sorted(schema["routines"].items())), ""]
        if schema.get("synonymes"):
            out += ["**Synonymes** : " + " ; ".join(
                f"`{n}` → `{r.get('cible')}`"
                for n, r in sorted(schema["synonymes"].items())), ""]

    if inter:
        out += ["## Liens avec d'autres bases", ""] \
            + [_lien(l) for l in inter] + [""]
    dependances = [l for l in liens if l.get("type") == "dependance"
                   and not l.get("inter_base")]
    if dependances:
        out += ["## Dépendances d'objets", "",
                "Ce que les vues et les routines de la base lisent, dans la "
                "base même.", ""] \
            + [_lien(l) for l in dependances] + [""]
    notes = _notes_de(doc, nom)
    if notes:
        out += ["## Notes de fonctionnement", ""]
        for n in notes:
            out += [f"- **{_c(n['sujet'])}** ({n['id']}) — {_c(n['texte'])}"]
        out += [""]
    return "\n".join(out).rstrip() + "\n"


def _page_table(schema: str, nom: str, table: dict, liens: list) -> list[str]:
    nature = " · ".join(str(x) for x in (table.get("type"), table.get("role"))
                        if x)
    out = [f"### `{qualifie(schema, nom)}`" + (f" — {nature}" if nature
                                                else ""), ""]
    for cle, libelle in (("description", ""),
                         ("description_catalogue", "Au catalogue : "),
                         ("remarques", "Remarque : ")):
        if table.get(cle):
            out += [libelle + _valeur(table[cle]).strip(), ""]
    faits = [f"domaine : {table['domaine']}" if table.get("domaine") else "",
             f"{table['lignes']} ligne(s)" if table.get("lignes") is not None
             else "",
             "données sensibles" if table.get("sensible") else ""]
    if any(faits):
        out += [" · ".join(f for f in faits if f), ""]
    pk = {c.lower() for c in table.get("cle_primaire") or ()}
    fk = {str(c).lower() for l in liens if l.get("type") in _RELATIONS
          and _meme(l["source"].get("objet"), nom)
          and _meme(l["source"].get("schema"), schema)
          for c in l["source"].get("colonnes") or ()}
    if table["colonnes"]:
        lignes = []
        for c, col in sorted(table["colonnes"].items(),
                             key=lambda kv: kv[1].get("position") or 0):
            marques = [m for m, oui in (
                ("PK", c.lower() in pk), ("FK", c.lower() in fk),
                ("identité", col.get("identite")),
                ("calculée", col.get("calculee"))) if oui]
            lignes.append([
                col.get("position"), c, col.get("type"),
                "oui" if col.get("nullable") else "non", ", ".join(marques),
                _dit(col)])
        out += _tableau(["#", "Colonne", "Type", "Null", "Clé",
                         "Description"], lignes) + [""]
    index = [i for i in table.get("index") or () if i.get("nature") != "PK"]
    if index:
        out += ["Index : " + " ; ".join(
            f"{i.get('nature')} `{i.get('nom')}` "
            f"({', '.join(i.get('colonnes') or ())})" for i in index), ""]
    if liens:
        out += ["Liens :", ""] + [_lien(l) for l in liens] + [""]
    return out


# ----------------------------------------------------------------------
# L'instance
# ----------------------------------------------------------------------
def page_instance(doc: dict) -> str:
    inst = doc.get("instance") or {}
    bases = doc.get("bases") or {}
    explorees = {b: base for b, base in bases.items() if base.get("releves")}
    autres = sorted(b for b in bases if b not in explorees)
    out = [f"# Instance {inst.get('serveur') or ''}".rstrip(), "",
           f"> Vue d'ensemble de l'instance. {AVIS}", ""]
    if inst.get("version"):
        out += [f"SQL Server {inst.get('version')} ({inst.get('edition')})",
                ""]
    if doc.get("synthese"):
        out += ["## Vision d'ensemble", "", doc["synthese"], ""]

    out += [f"## Bases explorées ({len(explorees)})", ""]
    if explorees:
        lignes, fichier = [], fichiers(explorees)
        for b, base in sorted(explorees.items()):
            tables = [t for s in base["schemas"].values()
                      for t in s["tables"].values()]
            lignes.append([
                f"[{b}]({fichier[b]})", base.get("description"),
                base.get("domaine"), len(tables),
                sum(1 for t in tables if t.get("description")),
                ", ".join(sorted(base["releves"]))])
        out += _tableau(["Base", "Description", "Domaine", "Tables",
                         "Décrites", "Relevés faits"], lignes) + [""]
    else:
        out += ["Aucune pour l'instant.", ""]
    if autres:
        out += [f"## Bases connues, pas encore explorées ({len(autres)})",
                "", ", ".join(autres), ""]

    inter = [l for l in doc.get("liens") or () if l.get("inter_base")]
    if inter:
        out += [f"## Liens entre bases ({len(inter)})", ""] \
            + [_lien(l) for l in inter] + [""]
    domaines = doc.get("domaines") or {}
    if domaines:
        out += ["## Domaines fonctionnels", ""]
        for nom, dom in domaines.items():
            out += [f"- **{_c(nom)}**"
                    + (f" — {_c(dom['description'])}"
                       if dom.get("description") else "")
                    + (f" : {', '.join(dom['objets'])}"
                       if dom.get("objets") else "")]
        out += [""]
    notes = doc.get("notes") or []
    if notes:
        out += [f"## Notes de fonctionnement ({len(notes)})", ""]
        for n in notes:
            out += [f"### {n['id']} — {n['sujet']}", "", n["texte"], ""]
            if n.get("objets"):
                out += ["Objets : " + ", ".join(f"`{o}`"
                                                for o in n["objets"]), ""]
    recettes = doc.get("recettes") or []
    if recettes:
        out += [f"## Recettes ({len(recettes)})", "",
                "Des requêtes mises au point par Copilot ; « Extraire en "
                "CSV » les exécute en entier vers un fichier.", ""]
        for r in recettes:
            out += [f"### {r['id']} — {r['titre']}", "",
                    f"Base : `{r.get('base') or '?'}` · "
                    + ("éprouvée" if r.get("eprouvee")
                       else "jamais exécutée telle quelle"), ""]
            if r.get("description"):
                out += [r["description"], ""]
            out += ["```sql", r["requete"], "```", ""]
    sessions = doc.get("sessions") or []
    if sessions:
        out += [f"## Sessions ({len(sessions)})", ""] + _tableau(
            ["Session", "Début", "État", "Directive", "Compte rendu"],
            [[s["nom"], (s.get("debut") or "").replace("T", " "),
              {"terminee": "terminée", "en_cours": "en cours"}.get(
                  s.get("etat"), s.get("etat")),
              s.get("directive") or "(exploration)", s.get("compte_rendu")]
             for s in sessions]) + [""]
    return "\n".join(out).rstrip() + "\n"


# ----------------------------------------------------------------------
def verser(doc: dict, dossier: Path) -> list[Path]:
    """Écrit la vue d'ensemble et un fichier par base explorée. Rend les
    fichiers RÉÉCRITS — ceux dont le contenu avait changé."""
    dossier = Path(dossier)
    bases = doc.get("bases") or {}
    explorees = [b for b, base in bases.items() if base.get("releves")]
    if not explorees and not doc.get("notes") and not doc.get("recettes"):
        return []                     # mémoire vide : rien à verser encore
    pages = {INDEX: page_instance(doc)}
    for b, fichier in fichiers(explorees).items():
        pages[fichier] = page_base(doc, b)
    ecrits = []
    for fichier, texte in pages.items():
        chemin = dossier / fichier
        empreinte = hash(texte)
        try:
            if chemin.is_file() and (
                    _ecrit.get(str(chemin)) == empreinte
                    or chemin.read_text(encoding="utf-8") == texte):
                _ecrit[str(chemin)] = empreinte
                continue
        except (OSError, UnicodeError):
            pass
        dossier.mkdir(parents=True, exist_ok=True)
        ecrire_atomique(chemin, texte)
        _ecrit[str(chemin)] = empreinte
        ecrits.append(chemin)
    return ecrits


def main(argv=None) -> int:
    import argparse
    import json
    p = argparse.ArgumentParser(
        prog="python -m inspectdb.structure",
        description="Verse la structure d'un descripteur en fichiers "
                    "Markdown : un par base, plus la vue d'ensemble.")
    p.add_argument("descripteur", help="le descripteur.json d'une instance")
    p.add_argument("-o", "--sortie", required=True,
                   help="le dossier où écrire")
    a = p.parse_args(argv)
    try:
        doc = json.loads(Path(a.descripteur).read_text(encoding="utf-8"))
        ecrits = verser(doc, Path(a.sortie))
    except (OSError, ValueError) as e:
        print(f"échec : {e}")
        return 1
    print(f"{len(ecrits)} fichier(s) écrit(s) dans {a.sortie}")
    return 0


__all__ = ["verser", "page_base", "page_instance", "nom_fichier", "fichiers",
           "INDEX"]

if __name__ == "__main__":
    raise SystemExit(main())
