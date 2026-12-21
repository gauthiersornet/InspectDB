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
"""Du descripteur JSON au DIAGRAMME DE CLASSES UML.

    python -m inspectdb.uml sessions\\<nom>\\descripteur.json -o schema.html

Une table (ou une vue) devient une classe, ses colonnes des attributs, une
base et un schéma des paquets, un lien du descripteur une association :

    clé étrangère déclarée      association pleine, multiplicités
    clé étrangère implicite     association pointillée « implicite »
    homologue, flux, autre      pointillé, étiqueté
    dépendance (vue → table)    dépendance « use »

Trois sorties, choisies par l'extension du fichier :

    .html   le diagramme Mermaid dans une page qui s'ouvre dans le navigateur
            (la page charge la bibliothèque Mermaid depuis un CDN ; le schéma,
            lui, ne quitte pas le poste) ;
    .mmd    le texte Mermaid seul (aperçu Markdown de VS Code, GitLab, GitHub) ;
    .puml   PlantUML (demande Java, ou un serveur PlantUML À SOI — pas le
            serveur public : il recevrait la structure de l'instance).

Une instance entière ne tient pas sur un diagramme lisible : on filtre par
base ou par domaine, on réduit les colonnes aux clés, ou l'on découpe en un
diagramme par base / par domaine. Un lien qui sort de la sélection n'est pas
perdu : la table d'en face est dessinée en classe vide, marquée « externe ».
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

COLONNES = ("toutes", "cles", "aucune")
FORMATS = {".html": "html", ".htm": "html", ".mmd": "mermaid",
           ".mermaid": "mermaid", ".md": "markdown", ".puml": "plantuml",
           ".plantuml": "plantuml", ".pu": "plantuml"}
RELATIONS = ("fk_declaree", "fk_implicite")
ROUGE = "#C0392B"          # les liens inter-base, en PlantUML

MERMAID_CDN = "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs"


# ----------------------------------------------------------------------
# Le modèle : ce qui sera dessiné, indépendamment de la syntaxe
# ----------------------------------------------------------------------
class Classe:
    def __init__(self, cle: tuple, table: Optional[dict], externe: str = ""):
        self.base, self.schema, self.nom = cle
        self.cle = cle
        self.table = table or {}
        self.externe = externe      # "", "externe" ou "hors périmètre"
        self.ident = ""
        self.attributs: list[str] = []

    @property
    def stereotypes(self) -> list[str]:
        if self.externe:
            return [self.externe]
        s = []
        if (self.table.get("type") or "table") != "table":
            s.append(str(self.table["type"]))
        if self.table.get("role"):
            s.append(str(self.table["role"]))
        return s


class Association:
    def __init__(self, lien: dict, source: Classe, cible: Classe):
        self.lien, self.source, self.cible = lien, source, cible
        self.type = lien.get("type") or "autre"
        self.inter_base = bool(lien.get("inter_base")) or (
            source.base.lower() != cible.base.lower())
        self.mult_source, self.mult_cible = "", ""
        self.etiquette = ""


def _plat(texte, limite: int = 0) -> str:
    propre = " ".join(str(texte or "").split())
    return propre[:limite - 1] + "…" if limite and len(propre) > limite \
        else propre


def _tables(doc: dict):
    for b, base in (doc.get("bases") or {}).items():
        for s, schema in (base.get("schemas") or {}).items():
            for t, table in (schema.get("tables") or {}).items():
                yield (b, s, t), table


def _multiplicites(lien: dict, source: Classe) -> tuple[str, str]:
    card = str(lien.get("cardinalite") or "").upper().replace(" ", "")
    gauche, droite = {"N:1": ("*", "1"), "1:N": ("1", "*"), "1:1": ("1", "1"),
                      "N:N": ("*", "*"), "0..1:N": ("0..1", "*"),
                      "N:0..1": ("*", "0..1")}.get(card, ("", ""))
    if droite == "1":
        # Une clé étrangère dont toutes les colonnes sont facultatives.
        cols = source.table.get("colonnes") or {}
        bas = {k.lower(): v for k, v in cols.items()}
        portees = [bas.get(str(c).lower()) for c in
                   (lien.get("source") or {}).get("colonnes") or ()]
        if portees and all(c and c.get("nullable") for c in portees):
            droite = "0..1"
    return gauche, droite


def _etiquette(a: Association) -> str:
    l = a.lien
    cs = [str(c) for c in (l.get("source") or {}).get("colonnes") or ()]
    cc = [str(c) for c in (l.get("cible") or {}).get("colonnes") or ()]
    if cs and [c.lower() for c in cs] != [c.lower() for c in cc] and cc:
        texte = f"{', '.join(cs)} → {', '.join(cc)}"
    else:
        texte = ", ".join(cs or cc)
    marque = {"fk_declaree": "", "fk_implicite": "«implicite»",
              "dependance": "«use»"}.get(a.type, f"«{a.type}»")
    if a.type != "fk_declaree" and l.get("confiance") in ("moyenne", "faible"):
        marque += f" confiance {l['confiance']}"
    return " ".join(p for p in (texte, marque) if p)


def modele(doc: dict, bases: Iterable[str] = (), domaine: str = "",
           colonnes: str = "toutes", liees: bool = False,
           dependances: bool = True) -> tuple[list[Classe], list[Association]]:
    """Choisit les classes et les associations à dessiner."""
    if colonnes not in COLONNES:
        raise ValueError(f"colonnes : {' | '.join(COLONNES)}")
    toutes = dict(_tables(doc))
    index = {tuple(p.lower() for p in k): k for k in toutes}
    veut_bases = {b.lower() for b in bases}
    veut_domaine = (domaine or "").strip().lower()

    def retenue(cle, table) -> bool:
        if veut_bases and cle[0].lower() not in veut_bases:
            return False
        return not veut_domaine or \
            str(table.get("domaine") or "").strip().lower() == veut_domaine

    choisies = {k for k, t in toutes.items() if retenue(k, t)}

    def bout(e: dict):
        """La clé de la table d'un bout de lien, et si elle est connue."""
        brut = (str(e.get("base") or ""), str(e.get("schema") or ""),
                str(e.get("objet") or ""))
        connue = index.get(tuple(p.lower() for p in brut))
        return (connue or brut), connue is not None

    classes: dict = {}

    def classe(cle, connue: bool) -> Classe:
        if cle not in classes:
            if cle in choisies:
                classes[cle] = Classe(cle, toutes[cle])
            else:
                classes[cle] = Classe(cle, toutes.get(cle), "externe"
                                      if connue else "hors périmètre")
        return classes[cle]

    associations: list[Association] = []
    etrangeres: dict = {}          # table -> ses colonnes porteuses d'un lien
    for lien in doc.get("liens") or ():
        genre = lien.get("type")
        if genre == "synonyme" or (genre == "dependance" and not dependances):
            continue
        (ks, s_connue), (kc, c_connue) = (bout(lien.get("source") or {}),
                                          bout(lien.get("cible") or {}))
        if not ks[2] or not kc[2] or ks == kc and genre == "dependance":
            continue
        # Une dépendance ne se dessine qu'entre deux tables/vues connues :
        # une procédure n'est pas une classe.
        if genre == "dependance" and not (s_connue and c_connue):
            continue
        # Le bout SOURCE d'une relation doit exister ; la cible peut être
        # hors périmètre (c'est justement ce qu'on veut voir).
        if not s_connue and not c_connue:
            continue
        if ks not in choisies and kc not in choisies:
            continue
        a = Association(lien, classe(ks, s_connue), classe(kc, c_connue))
        if genre in RELATIONS:
            a.mult_source, a.mult_cible = _multiplicites(lien, a.source)
            etrangeres.setdefault(ks, set()).update(
                str(c).lower() for c in (lien.get("source") or {}).get(
                    "colonnes") or ())
        a.etiquette = _etiquette(a)
        associations.append(a)

    if not liees:
        for cle in choisies:
            classe(cle, True)

    for c in classes.values():
        if c.externe or colonnes == "aucune":
            continue
        pk = {str(x).lower() for x in c.table.get("cle_primaire") or ()}
        fk = etrangeres.get(c.cle, set())
        cols = sorted((c.table.get("colonnes") or {}).items(),
                      key=lambda kv: (kv[1].get("position") or 9999, kv[0]))
        for nom, col in cols:
            est_pk, est_fk = nom.lower() in pk, nom.lower() in fk
            if colonnes == "cles" and not (est_pk or est_fk):
                continue
            ligne = f"{nom} : {col.get('type') or '?'}"
            if est_pk:
                ligne += " «PK»"
            if est_fk:
                ligne += " «FK»"
            if col.get("nullable") and not est_pk:
                ligne += " [0..1]"
            c.attributs.append(ligne)

    rangees = sorted(classes.values(),
                     key=lambda c: tuple(p.lower() for p in c.cle))
    for i, c in enumerate(rangees, 1):
        c.ident = f"C{i}"
    associations.sort(key=lambda a: (a.source.ident, a.cible.ident, a.type))
    return rangees, associations


def _par_paquet(classes: list[Classe]) -> dict:
    paquets: dict = {}
    for c in classes:
        paquets.setdefault(c.base, {}).setdefault(c.schema, []).append(c)
    return paquets


def _titre(doc: dict, bases, domaine) -> str:
    instance = (doc.get("instance") or {})
    nom = instance.get("serveur") or instance.get("nom") or "instance"
    quoi = []
    if bases:
        quoi.append("base " + ", ".join(bases))
    if domaine:
        quoi.append(f"domaine {domaine}")
    return f"{nom} — " + (" · ".join(quoi) if quoi else "vue d'ensemble")


# ----------------------------------------------------------------------
# PlantUML
# ----------------------------------------------------------------------
def _puml(texte: str) -> str:
    # « \n » serait un saut de ligne : la barre oblique inverse s'écrit en clair.
    return _plat(texte).replace('"', "'").replace("\\", "<U+005C>")


def plantuml(classes: list[Classe], associations: list[Association],
             titre: str = "", descriptions: bool = False) -> str:
    out = ["@startuml", f"title {_puml(titre)}" if titre else "",
           "hide circle", "hide empty members", "left to right direction",
           "skinparam shadowing false",
           "skinparam class {", "  BackgroundColor<<externe>> #EEEEEE",
           "  BackgroundColor<<hors périmètre>> #EEEEEE", "}", ""]
    n_schema = 0
    for base, schemas in _par_paquet(classes).items():
        out.append(f'package "{_puml(base) or "?"}" <<Database>> {{')
        for schema, membres in schemas.items():
            n_schema += 1
            out.append(f'  package "{_puml(schema) or "(schéma inconnu)"}" '
                       f'as S{n_schema} {{')
            for c in membres:
                stereo = "".join(f" <<{_puml(s)}>>" for s in c.stereotypes)
                if c.attributs:
                    out.append(f'    class "{_puml(c.nom)}" as {c.ident}'
                               f'{stereo} {{')
                    # {field} : sans lui, « varchar(50) » ferait une méthode.
                    out += [f"      {{field}} {_puml(a)}" for a in c.attributs]
                    out.append("    }")
                else:
                    out.append(f'    class "{_puml(c.nom)}" as {c.ident}{stereo}')
            out.append("  }")
        out.append("}")
    out.append("")
    if descriptions:
        for c in classes:
            if c.table.get("description") and not c.externe:
                out.append(f"note top of {c.ident} : "
                           f"{_puml(_plat(c.table['description'], 160))}")
        out.append("")
    for a in associations:
        plein = a.type == "fk_declaree"
        couleur = f"[{ROUGE}]" if a.inter_base else ""
        if a.type == "homologue":
            fleche = f".{couleur}." if couleur else ".."
        elif plein:
            fleche = f"-{couleur}->" if couleur else "-->"
        else:
            fleche = f".{couleur}.>" if couleur else "..>"
        gauche = f' "{a.mult_source}"' if a.mult_source else ""
        droite = f' "{a.mult_cible}"' if a.mult_cible else ""
        ligne = f"{a.source.ident}{gauche} {fleche}{droite} {a.cible.ident}"
        if a.etiquette:
            ligne += f" : {_puml(a.etiquette)}"
        out.append(ligne)
    out += ["", "legend right", "  trait plein : clé étrangère déclarée",
            "  pointillé : lien implicite, homologue, flux ou dépendance",
            "  rouge : lien entre deux bases", "endlegend", "@enduml"]
    return "\n".join(l for l in out if l is not None) + "\n"


# ----------------------------------------------------------------------
# Mermaid
# ----------------------------------------------------------------------
def _mmd(texte: str) -> str:
    """Un texte sûr dans un libellé Mermaid entre guillemets."""
    return _plat(texte).replace('"', "'").replace("`", "'")


def _mmd_membre(texte: str) -> str:
    # Une parenthèse ferait du membre une MÉTHODE : varchar(50) → varchar[50].
    return (_plat(texte).replace("(", "[").replace(")", "]")
            .replace("{", "[").replace("}", "]").replace('"', "'")
            .replace("~", "-"))


def _mmd_stereo(texte: str) -> str:
    # Lettres, chiffres et soulignés : un espace y est une erreur de syntaxe.
    return re.sub(r"[^\w]+", "_", _plat(texte)).strip("_") or "x"


def _mmd_etiquette(texte: str) -> str:
    # L'étiquette d'une relation ne supporte ni < > ni ; ni guillemets.
    return _plat(re.sub(r"[^\w\s,.→«»⇄'/-]", " ", _plat(texte)))


def _mmd_nom(texte: str) -> str:
    return re.sub(r"\W+", "_", texte, flags=re.A).strip("_") or "x"


def mermaid(classes: list[Classe], associations: list[Association],
            titre: str = "", descriptions: bool = False) -> str:
    out = []
    if titre:
        # YAML entre apostrophes : « SERVEUR\INSTANCE » y reste tel quel.
        out += ["---", "title: '" + _plat(titre).replace("'", "''") + "'",
                "---"]
    out += ["classDiagram", "direction LR"]
    vus: set = set()
    for base, schemas in _par_paquet(classes).items():
        for schema, membres in schemas.items():
            # Un espace de noms par base.schéma ; son nom doit être unique.
            nom = _mmd_nom(f"{base}.{schema}" if schema else base)
            while nom.lower() in vus:
                nom += "_"
            vus.add(nom.lower())
            out.append(f"namespace {nom} {{")
            for c in membres:
                # Tout dans le CORPS de la classe : c'est la seule écriture
                # qui accepte « nom : type » et un stéréotype accentué.
                corps = [f"<<{_mmd_stereo(' '.join(c.stereotypes))}>>"] \
                    if c.stereotypes else []
                corps += [_mmd_membre(a) for a in c.attributs]
                tete = f'  class {c.ident}["{_mmd(c.nom)}"]'
                if corps:
                    out.append(tete + " {")
                    out += [f"    {l}" for l in corps]
                    out.append("  }")
                else:
                    out.append(tete)
            out.append("}")
    if descriptions:
        for c in classes:
            if c.table.get("description") and not c.externe:
                out.append(f'note for {c.ident} '
                           f'"{_mmd(_plat(c.table["description"], 160))}"')
    for a in associations:
        fleche = ".." if a.type == "homologue" else \
            "-->" if a.type == "fk_declaree" else "..>"
        gauche = f' "{a.mult_source}"' if a.mult_source else ""
        droite = f' "{a.mult_cible}"' if a.mult_cible else ""
        etiquette = a.etiquette + (" ⇄ inter-base" if a.inter_base else "")
        ligne = f"{a.source.ident}{gauche} {fleche}{droite} {a.cible.ident}"
        if etiquette.strip():
            ligne += f" : {_mmd_etiquette(etiquette)}"
        out.append(ligne)
    return "\n".join(out) + "\n"


PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<title>__TITRE__</title>
<style>
 body { font-family: "Segoe UI", sans-serif; margin: 1.2em; color: #222; }
 h1 { font-size: 1.15em; margin: 0 0 .2em; }
 p { margin: .2em 0 1em; color: #555; font-size: .9em; }
 .mermaid { overflow: auto; }
 details { margin-top: 1.5em; font-size: .85em; }
 pre { background: #f4f4f4; padding: .8em; overflow: auto; }
</style></head><body>
<h1>__TITRE__</h1>
<p>__LEGENDE__</p>
<pre class="mermaid">
__DIAGRAMME__</pre>
<details><summary>Source Mermaid</summary><pre>__DIAGRAMME__</pre></details>
<script type="module">
 import mermaid from "__CDN__";
 mermaid.initialize({ startOnLoad: false, securityLevel: "strict",
                      maxTextSize: 2000000, maxEdges: 5000 });
 try {
   await mermaid.run({ querySelector: "pre.mermaid" });
 } catch (e) {
   const p = document.createElement("p");
   p.id = "erreur";
   p.style.color = "#b00";
   p.textContent = "Le diagramme n'a pas pu être dessiné : " + (e.message || e);
   document.querySelector("pre.mermaid").before(p);
 }
</script>
<noscript>Ce diagramme demande JavaScript, et l'accès au CDN de Mermaid.</noscript>
</body></html>
"""

LEGENDE = ("Trait plein : clé étrangère déclarée · pointillé : lien implicite, "
           "homologue, flux ou dépendance · « ⇄ inter-base » : lien entre deux "
           "bases · classe « externe » : table hors de la sélection.")


def page_html(texte_mermaid: str, titre: str) -> str:
    return (PAGE.replace("__TITRE__", html.escape(titre or "Diagramme"))
            .replace("__LEGENDE__", html.escape(LEGENDE))
            .replace("__DIAGRAMME__", html.escape(texte_mermaid, quote=False))
            .replace("__CDN__", MERMAID_CDN))


# ----------------------------------------------------------------------
def generer(doc: dict, format: str = "mermaid", bases: Iterable[str] = (),
            domaine: str = "", colonnes: str = "toutes", liees: bool = False,
            dependances: bool = True, descriptions: bool = False,
            ) -> tuple[str, int, int]:
    """Rend `(texte, nombre de classes, nombre d'associations)`."""
    bases = [b for b in bases if b]
    classes, associations = modele(doc, bases, domaine, colonnes, liees,
                                   dependances)
    titre = _titre(doc, bases, domaine)
    if format == "plantuml":
        texte = plantuml(classes, associations, titre, descriptions)
    else:
        texte = mermaid(classes, associations, titre, descriptions)
        if format == "html":
            texte = page_html(texte, titre)
        elif format == "markdown":
            texte = f"# {titre}\n\n{LEGENDE}\n\n```mermaid\n{texte}```\n"
    return texte, len(classes), len(associations)


def groupes(doc: dict, selon: str) -> list[str]:
    """Les bases, ou les domaines, qui portent au moins une table."""
    if selon == "base":
        return sorted({k[0] for k, _ in _tables(doc)}, key=str.lower)
    return sorted({str(t.get("domaine")).strip() for _, t in _tables(doc)
                   if str(t.get("domaine") or "").strip()}, key=str.lower)


def format_de(chemin: Path) -> str:
    try:
        return FORMATS[Path(chemin).suffix.lower()]
    except KeyError:
        raise ValueError(f"extension inconnue « {Path(chemin).suffix} » — "
                         f"{' '.join(sorted(FORMATS))}") from None


def ecrire(doc: dict, sortie: Path, decouper: str = "", **options) -> list:
    """Écrit le ou les diagrammes. Rend `[(chemin, classes, associations)]`.

    `decouper` : "" (un seul fichier), "base" ou "domaine" (un fichier par
    groupe, nommé d'après `sortie`).
    """
    sortie = Path(sortie)
    genre = format_de(sortie)
    faits = []
    if not decouper:
        texte, nc, na = generer(doc, genre, **options)
        sortie.write_text(texte, encoding="utf-8")
        return [(sortie, nc, na)]
    for nom in groupes(doc, decouper):
        cible = sortie.with_name(
            f"{sortie.stem}_{re.sub(r'[^\w.-]+', '_', nom)}{sortie.suffix}")
        filtre = dict(options)
        filtre.update({"bases": [nom]} if decouper == "base"
                      else {"domaine": nom})
        texte, nc, na = generer(doc, genre, **filtre)
        cible.write_text(texte, encoding="utf-8")
        faits.append((cible, nc, na))
    return faits


def main(argv: Optional[list] = None) -> int:
    p = argparse.ArgumentParser(
        prog="python -m inspectdb.uml",
        description="Diagramme de classes UML à partir d'un descripteur "
                    "InspectDB (descripteur.json).")
    p.add_argument("descripteur", type=Path)
    p.add_argument("-o", "--sortie", type=Path,
                   help=".html (défaut), .mmd, .md ou .puml")
    p.add_argument("--base", action="append", default=[],
                   help="ne garder que cette base (répétable)")
    p.add_argument("--domaine", default="", help="ne garder que ce domaine")
    p.add_argument("--colonnes", choices=COLONNES, default="toutes",
                   help="toutes, clés seulement (PK/FK), ou aucune")
    p.add_argument("--liees", action="store_true",
                   help="seulement les tables qui portent un lien")
    p.add_argument("--sans-dependances", action="store_true",
                   help="ne pas dessiner les dépendances vue → table")
    p.add_argument("--descriptions", action="store_true",
                   help="ajouter la description de chaque table en note")
    p.add_argument("--decouper", choices=("base", "domaine"), default="",
                   help="un diagramme par base ou par domaine")
    a = p.parse_args(argv)
    try:
        doc = json.loads(a.descripteur.read_text(encoding="utf-8"))
        sortie = a.sortie or a.descripteur.with_name(
            a.descripteur.stem + "_uml.html")
        faits = ecrire(doc, sortie, a.decouper, bases=a.base,
                       domaine=a.domaine, colonnes=a.colonnes, liees=a.liees,
                       dependances=not a.sans_dependances,
                       descriptions=a.descriptions)
    except (OSError, ValueError) as e:
        print(f"échec : {e}", file=sys.stderr)
        return 1
    for chemin, nc, na in faits:
        print(f"{chemin} — {nc} classe(s), {na} association(s)")
    if not faits:
        print("rien à dessiner : aucun groupe trouvé dans le descripteur")
    return 0


if __name__ == "__main__":
    sys.exit(main())
