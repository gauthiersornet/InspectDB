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
"""L'accès à l'instance SQL Server — connexion, exécution bornée, catalogue.

La connexion reprend celle de `sync_databases.py` (pyodbc, repli de driver,
`TrustServerCertificate`). Ce qui s'y ajoute tient au contexte : on interroge
une instance de PRODUCTION pour l'analyser, donc

  • chaque requête tourne dans une transaction toujours ANNULÉE ;
  • la session est en READ UNCOMMITTED avec un délai de verrou court : une
    analyse ne doit jamais faire attendre l'application ;
  • le nombre de lignes rapatriées et la durée sont bornés.

Les requêtes de CATALOGUE sont écrites ici une fois pour toutes : Copilot les
demande par leur nom, l'outil garantit leur forme, et leur résultat se range
tel quel dans le descripteur.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger("inspectdb.sql")

# Du plus récent au plus ancien (repris de sync_databases.py).
ORDRE_DRIVERS = [
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "ODBC Driver 13.1 for SQL Server",
    "ODBC Driver 13 for SQL Server",
    "SQL Server Native Client 11.0",
    "SQL Server",
]

BASES_SYSTEME = ("master", "model", "msdb", "tempdb")

# Plafond des relevés de catalogue : ils alimentent le descripteur EN ENTIER,
# donc on ne les coupe pas au plafond d'affichage.
MAX_CATALOGUE = 200_000


def drivers_disponibles() -> list[str]:
    try:
        import pyodbc
        return [d for d in pyodbc.drivers() if "sql server" in d.lower()]
    except Exception:                                         # noqa: BLE001
        return []


def choisir_driver(demande: str, disponibles: Sequence[str]) -> Optional[str]:
    """Le driver demandé s'il est installé, sinon le plus récent présent."""
    demande = (demande or "").strip().strip("{}")
    if demande in disponibles:
        return demande
    for candidat in ORDRE_DRIVERS:
        if candidat in disponibles:
            return candidat
    return None


def lire_env(dossier: Optional[Path] = None) -> dict:
    """Pré-remplissage depuis l'environnement, puis un `.env` s'il existe.

    Mêmes noms que la configuration de `sync_databases.py`. Rien n'est écrit :
    on LIT, et le mot de passe ne quitte pas la mémoire.
    """
    valeurs = dict(os.environ)
    fichier = (dossier or Path.cwd()) / ".env"
    if fichier.is_file():
        try:
            for ligne in fichier.read_text(encoding="utf-8").splitlines():
                ligne = ligne.strip()
                if not ligne or ligne.startswith("#") or "=" not in ligne:
                    continue
                cle, _, val = ligne.partition("=")
                valeurs.setdefault(cle.strip(), val.strip().strip("'\""))
        except OSError:
            pass

    def premier(*cles):
        for c in cles:
            if valeurs.get(c):
                return valeurs[c]
        return ""

    return {
        "serveur": premier("SQLSERVER_SERVER", "SQLSERVER_HOST"),
        "utilisateur": premier("SQLSERVER_USERNAME", "SQLSERVER_USERNAM",
                               "SQLSERVER_USER"),
        "mot_de_passe": premier("SQLSERVER_PASSWORD"),
        "driver": premier("SQLSERVER_DRIVER"),
    }


@dataclass
class Parametres:
    serveur: str = ""
    authentification: str = "sql"          # "sql" | "windows"
    utilisateur: str = ""
    mot_de_passe: str = field(default="", repr=False)
    driver: str = ""
    # Non vide quand la connexion vient du COFFRE : c'est alors le seul nom
    # qui se dise. L'adresse et le compte ne s'affichent ni ne s'écrivent.
    libelle: str = ""

    def publics(self) -> dict:
        """Ce qui peut s'écrire sur disque : tout, SAUF le mot de passe — et,
        pour une connexion du coffre, sauf l'adresse et le compte."""
        if self.libelle:
            return {"coffre": self.libelle,
                    "authentification": self.authentification}
        return {"serveur": self.serveur,
                "authentification": self.authentification,
                "utilisateur": self.utilisateur, "driver": self.driver}

    def taire(self, texte: str) -> str:
        """Retire d'un message ce qui ne doit pas se lire : le mot de passe,
        toujours ; l'adresse et le compte aussi, pour une connexion du
        coffre. Un message ODBC cite volontiers le serveur et le login."""
        texte = str(texte)
        if self.mot_de_passe:
            texte = texte.replace(self.mot_de_passe, "•••")
        if not self.libelle:
            return texte
        hote = re.sub(r"^(tcp|np|lpc):", "", self.serveur.strip(), flags=re.I)
        caches = {self.serveur.strip(), hote, re.split(r"[,\\]", hote)[0],
                  self.utilisateur.strip()}
        for mot in sorted((m for m in caches if len(m) >= 2), key=len,
                          reverse=True):
            texte = re.sub(r"(?<!\w)" + re.escape(mot) + r"(?!\w)", "•••",
                           texte, flags=re.I)
        return texte


@dataclass
class Resultat:
    colonnes: list = field(default_factory=list)
    lignes: list = field(default_factory=list)      # listes de valeurs JSON
    tronque: bool = False
    duree_s: float = 0.0
    erreur: str = ""
    nombre: int = 0                     # lignes versées (`Executeur.verser`)

    @property
    def ok(self) -> bool:
        return not self.erreur

    def dicts(self) -> list[dict]:
        return [dict(zip(self.colonnes, l)) for l in self.lignes]


def nom_cite(nom: str) -> str:
    """QUOTENAME : le seul endroit où un nom entre dans le texte d'une requête."""
    return "[" + str(nom).replace("]", "]]") + "]"


def _valeur_odbc(v: str) -> str:
    return "{" + str(v).replace("}", "}}") + "}"


def _json(v: Any) -> Any:
    """Une valeur de cellule, réduite à ce que JSON sait porter."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v if v == v and abs(v) != float("inf") else str(v)
    if isinstance(v, decimal.Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat(sep=" ") if isinstance(v, _dt.datetime) \
            else v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return "0x" + b[:16].hex() + ("…" if len(b) > 16 else "")
    return str(v)


class Executeur:
    """Une connexion, utilisée par UN fil à la fois (celui de l'agent)."""

    def __init__(self, params: Parametres, delai_requete: int = 30):
        self.params = params
        self.delai_requete = int(delai_requete)
        self.driver = ""
        self._conn = None

    # ------------------------------------------------------------------
    def connecter(self) -> tuple[bool, str]:
        try:
            import pyodbc
        except ImportError:
            return False, "pyodbc n'est pas installé (pip install pyodbc)"
        p = self.params
        if not p.serveur.strip():
            return False, "aucun serveur renseigné"
        driver = choisir_driver(p.driver, list(pyodbc.drivers()))
        if driver is None:
            return False, ("aucun driver ODBC SQL Server installé — installe "
                           "« Microsoft ODBC Driver 18 for SQL Server »")
        self.driver = driver
        morceaux = [f"DRIVER={{{driver}}}", f"SERVER={p.serveur.strip()}",
                    "DATABASE=master", "APP=InspectDB"]
        if p.authentification == "windows":
            morceaux.append("Trusted_Connection=yes")
        else:
            morceaux += [f"UID={_valeur_odbc(p.utilisateur)}",
                         f"PWD={_valeur_odbc(p.mot_de_passe)}"]
        if driver.startswith("ODBC Driver"):
            # Comme sync_databases.py : certificat accepté, pas de chiffrement
            # imposé. L'intention de lecture seule route vers un réplica quand
            # l'instance en a un, et ne coûte rien sinon.
            morceaux += ["TrustServerCertificate=yes", "Encrypt=no",
                         "ApplicationIntent=ReadOnly"]
        try:
            self._conn = pyodbc.connect(";".join(morceaux) + ";", timeout=15,
                                        autocommit=False)
            self._conn.timeout = self.delai_requete
            cur = self._conn.cursor()
            cur.execute("SET NOCOUNT ON; "
                        "SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; "
                        "SET LOCK_TIMEOUT 10000; SET DEADLOCK_PRIORITY LOW;")
            cur.close()
            self._conn.rollback()
        except Exception as e:                                # noqa: BLE001
            self._conn = None
            # Le message ODBC cite la chaîne de connexion SANS le mot de passe,
            # mais on ne le parie pas : on le retire s'il s'y trouvait.
            return False, f"connexion refusée : {p.taire(e)}"
        return True, (f"connecté à « {p.libelle} » ({driver})" if p.libelle
                      else f"connecté à {p.serveur} ({driver})")

    def fermer(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:                                 # noqa: BLE001
                pass
            self._conn = None

    @property
    def connecte(self) -> bool:
        return self._conn is not None

    # ------------------------------------------------------------------
    def executer(self, sql: str, base: str = "", params: Sequence = (),
                 max_lignes: int = 200) -> Resultat:
        """Exécute UNE requête de lecture. Ne lève jamais : l'erreur se rend.

        La transaction est annulée dans tous les cas — la garde statique a
        déjà écarté les écritures, ceci est la ceinture après les bretelles.
        """
        res = self._executer(sql, base, params, max_lignes)
        if res.erreur and self._connexion_perdue(res.erreur):
            logger.warning("connexion SQL perdue — une reconnexion est tentée")
            self.fermer()
            ok, motif = self.connecter()
            if not ok:
                return Resultat(erreur=f"connexion perdue, et {motif}")
            res = self._executer(sql, base, params, max_lignes)
        return res

    @staticmethod
    def _connexion_perdue(erreur: str) -> bool:
        return any(code in erreur for code in
                   ("08S01", "08003", "08007", "HYT01", "10054", "10053",
                    "Communication link failure"))

    def _executer(self, sql, base, params, max_lignes) -> Resultat:
        if self._conn is None:
            return Resultat(erreur="non connecté à l'instance")
        debut = time.monotonic()
        cur = None
        try:
            cur = self._conn.cursor()
            if base:
                cur.execute(f"USE {nom_cite(base)}")
            cur.execute(sql, *params) if params else cur.execute(sql)
            if cur.description is None:
                return Resultat(erreur="la requête ne rend aucun jeu de "
                                       "résultats",
                                duree_s=time.monotonic() - debut)
            colonnes = _noms_uniques([d[0] for d in cur.description])
            brutes = cur.fetchmany(int(max_lignes) + 1)
            tronque = len(brutes) > max_lignes
            lignes = [[_json(v) for v in l] for l in brutes[:max_lignes]]
            return Resultat(colonnes, lignes, tronque,
                            time.monotonic() - debut)
        except Exception as e:                                # noqa: BLE001
            return Resultat(erreur=self.params.taire(_message_sql(e)),
                            duree_s=time.monotonic() - debut)
        finally:
            try:
                if cur is not None:
                    cur.close()
                self._conn.rollback()
                if base:
                    c2 = self._conn.cursor()
                    c2.execute("USE master")
                    c2.close()
                    self._conn.rollback()
            except Exception:                                 # noqa: BLE001
                pass

    # ------------------------------------------------------------------
    def verser(self, sql: str, base: str, params: Sequence,
               sur_lot: Callable[[list, list], None], max_lignes: int = 0,
               lot: int = 2000, coupe=None) -> Resultat:
        """Exécute une requête de lecture et en VERSE toutes les lignes, lot
        par lot, à `sur_lot(colonnes, lignes)` — sans rien garder en mémoire.

        C'est le chemin des extractions : les valeurs sont rendues BRUTES
        (dates, décimaux, octets), à charge pour l'appelant de les écrire.
        `max_lignes` à 0 : pas de plafond. `coupe` (un Event) interrompt
        entre deux lots. Ne lève jamais ; la transaction est annulée.
        """
        if self._conn is None:
            return Resultat(erreur="non connecté à l'instance")
        debut = time.monotonic()
        cur, colonnes, n, tronque = None, [], 0, False
        try:
            cur = self._conn.cursor()
            if base:
                cur.execute(f"USE {nom_cite(base)}")
            cur.execute(sql, *params) if params else cur.execute(sql)
            if cur.description is None:
                return Resultat(erreur="la requête ne rend aucun jeu de "
                                       "résultats",
                                duree_s=time.monotonic() - debut)
            colonnes = _noms_uniques([d[0] for d in cur.description])
            sur_lot(colonnes, [])
            while True:
                if coupe is not None and coupe.is_set():
                    return Resultat(colonnes, [], True,
                                    time.monotonic() - debut,
                                    "extraction interrompue", n)
                brutes = cur.fetchmany(lot)
                if not brutes:
                    break
                if max_lignes and n + len(brutes) > max_lignes:
                    brutes, tronque = brutes[:max_lignes - n], True
                sur_lot(colonnes, [list(l) for l in brutes])
                n += len(brutes)
                if tronque:
                    break
            return Resultat(colonnes, [], tronque, time.monotonic() - debut,
                            "", n)
        except Exception as e:                                # noqa: BLE001
            return Resultat(colonnes, [], False, time.monotonic() - debut,
                            self.params.taire(_message_sql(e)), n)
        finally:
            try:
                if cur is not None:
                    cur.close()
                self._conn.rollback()
                if base:
                    c2 = self._conn.cursor()
                    c2.execute("USE master")
                    c2.close()
                    self._conn.rollback()
            except Exception:                                 # noqa: BLE001
                pass

    def bases(self) -> Resultat:
        sql, params = requete_catalogue("bases", {})
        return self.executer(sql, "", params, MAX_CATALOGUE)


def _noms_uniques(noms: list) -> list:
    vus, out = {}, []
    for i, n in enumerate(noms):
        n = n or f"col{i + 1}"
        vus[n] = vus.get(n, 0) + 1
        out.append(n if vus[n] == 1 else f"{n}_{vus[n]}")
    return out


def _message_sql(e: Exception) -> str:
    """Le message du serveur, sans l'habillage ODBC qui le précède."""
    texte = str(e.args[1]) if len(getattr(e, "args", ())) > 1 else str(e)
    for marque in ("[SQL Server]", "[ODBC SQL Server Driver]"):
        if marque in texte:
            texte = texte.split(marque)[-1]
    etat = e.args[0] if getattr(e, "args", None) else ""
    texte = " ".join(texte.split())
    return f"{texte} [{etat}]" if isinstance(etat, str) and etat else texte


# ============================================================================
# LE CATALOGUE — les relevés de métadonnées, nommés
# ============================================================================
# Chaque vue : ce qu'elle exige, ce qu'elle accepte, et sa requête. Les NOMS de
# base passent par `USE [base]` (cité) ; schéma et table passent en paramètres
# liés — rien de ce que Copilot écrit n'entre dans le texte SQL.
VUES = {
    "bases": {
        "aide": "les bases de l'instance (état, accessibilité)",
        "base": False},
    "serveurs_lies": {
        "aide": "les serveurs liés déclarés sur l'instance",
        "base": False},
    "schemas": {
        "aide": "les schémas d'une base, avec leurs volumes d'objets",
        "base": True},
    "tables": {
        "aide": "tables et vues d'une base (lignes, nb de colonnes, "
                "description) — filtres : schema, table (motif LIKE)",
        "base": True},
    "colonnes": {
        "aide": "colonnes (type, nullabilité, identité, défaut, description) "
                "— filtres : schema, table (motif LIKE)",
        "base": True},
    "cles": {
        "aide": "clés primaires, contraintes d'unicité et index — filtres : "
                "schema, table",
        "base": True},
    "fk": {
        "aide": "clés étrangères DÉCLARÉES — filtres : schema, table (source "
                "ou cible)",
        "base": True},
    "dependances": {
        "aide": "ce que vues/procédures/fonctions/déclencheurs référencent ; "
                "portee = « inter_base » (défaut : seulement ce qui sort de "
                "la base) ou « toutes »",
        "base": True},
    "synonymes": {
        "aide": "synonymes et l'objet (souvent d'une AUTRE base) qu'ils "
                "désignent",
        "base": True},
    "routines": {
        "aide": "vues, procédures, fonctions, déclencheurs — filtre : schema",
        "base": True},
    "definition": {
        "aide": "le code source d'une vue/procédure/fonction : schema + "
                "objet obligatoires",
        "base": True},
}


def _filtres(args: dict, col_schema: str, col_objet: str) -> tuple[str, list]:
    clauses, params = [], []
    if args.get("schema"):
        clauses.append(f"AND {col_schema} = ?")
        params.append(str(args["schema"]))
    if args.get("table"):
        clauses.append(f"AND {col_objet} LIKE ?")
        params.append(str(args["table"]))
    return " ".join(clauses), params


def requete_catalogue(vue: str, args: dict) -> tuple[str, list]:
    """La requête d'une vue de catalogue et ses paramètres liés.

    Lève `ValueError` sur une vue inconnue ou un argument manquant — le motif
    est rendu tel quel à Copilot.
    """
    if vue not in VUES:
        raise ValueError(f"vue de catalogue inconnue : « {vue} » (connues : "
                         f"{', '.join(VUES)})")

    if vue == "bases":
        return ("""
SELECT d.name AS base, d.state_desc AS etat, d.collation_name AS collation,
       d.compatibility_level AS compatibilite, d.create_date AS creee_le,
       d.is_read_only AS lecture_seule,
       CAST(HAS_DBACCESS(d.name) AS int) AS accessible,
       CAST(SERVERPROPERTY('ServerName') AS nvarchar(256)) AS serveur,
       CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(64)) AS version,
       CAST(SERVERPROPERTY('Edition') AS nvarchar(128)) AS edition
FROM sys.databases d
ORDER BY d.name""".strip(), [])

    if vue == "serveurs_lies":
        return ("""
SELECT s.name AS serveur_lie, s.product AS produit, s.provider AS fournisseur,
       s.data_source AS source, s.catalog AS catalogue
FROM sys.servers s
WHERE s.is_linked = 1
ORDER BY s.name""".strip(), [])

    if vue == "schemas":
        return ("""
SELECT s.name AS [schema],
       SUM(CASE WHEN o.type = 'U' THEN 1 ELSE 0 END) AS tables,
       SUM(CASE WHEN o.type = 'V' THEN 1 ELSE 0 END) AS vues,
       SUM(CASE WHEN o.type IN ('P','FN','IF','TF','TR') THEN 1 ELSE 0 END) AS routines
FROM sys.schemas s
JOIN sys.objects o ON o.schema_id = s.schema_id AND o.is_ms_shipped = 0
GROUP BY s.name
ORDER BY s.name""".strip(), [])

    if vue == "tables":
        f, p = _filtres(args, "s.name", "o.name")
        return (f"""
SELECT s.name AS [schema], o.name AS [table],
       CASE o.type WHEN 'U' THEN 'table' ELSE 'vue' END AS type,
       (SELECT SUM(p.rows) FROM sys.partitions p
         WHERE p.object_id = o.object_id AND p.index_id IN (0, 1)) AS lignes,
       (SELECT COUNT(*) FROM sys.columns c
         WHERE c.object_id = o.object_id) AS colonnes,
       o.create_date AS creee_le, o.modify_date AS modifiee_le,
       CAST(ep.value AS nvarchar(1000)) AS description
FROM sys.objects o
JOIN sys.schemas s ON s.schema_id = o.schema_id
LEFT JOIN sys.extended_properties ep
       ON ep.class = 1 AND ep.major_id = o.object_id AND ep.minor_id = 0
      AND ep.name = 'MS_Description'
WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0 {f}
ORDER BY s.name, o.name""".strip(), p)

    if vue == "colonnes":
        f, p = _filtres(args, "s.name", "o.name")
        return (f"""
SELECT s.name AS [schema], o.name AS [table], c.column_id AS position,
       c.name AS colonne, t.name AS type, c.max_length AS longueur,
       c.precision AS [precision], c.scale AS echelle,
       c.is_nullable AS nullable, c.is_identity AS identite,
       c.is_computed AS calculee,
       CAST(dc.definition AS nvarchar(200)) AS defaut,
       CAST(ep.value AS nvarchar(1000)) AS description
FROM sys.columns c
JOIN sys.objects o ON o.object_id = c.object_id
JOIN sys.schemas s ON s.schema_id = o.schema_id
JOIN sys.types t ON t.user_type_id = c.user_type_id
LEFT JOIN sys.default_constraints dc ON dc.object_id = c.default_object_id
LEFT JOIN sys.extended_properties ep
       ON ep.class = 1 AND ep.major_id = c.object_id
      AND ep.minor_id = c.column_id AND ep.name = 'MS_Description'
WHERE o.type IN ('U', 'V') AND o.is_ms_shipped = 0 {f}
ORDER BY s.name, o.name, c.column_id""".strip(), p)

    if vue == "cles":
        f, p = _filtres(args, "s.name", "o.name")
        return (f"""
SELECT s.name AS [schema], o.name AS [table], i.name AS [index],
       CASE WHEN i.is_primary_key = 1 THEN 'PK'
            WHEN i.is_unique_constraint = 1 THEN 'UQ'
            WHEN i.is_unique = 1 THEN 'UX' ELSE 'IX' END AS nature,
       ic.key_ordinal AS ordre, c.name AS colonne
FROM sys.indexes i
JOIN sys.objects o ON o.object_id = i.object_id
JOIN sys.schemas s ON s.schema_id = o.schema_id
JOIN sys.index_columns ic
       ON ic.object_id = i.object_id AND ic.index_id = i.index_id
      AND ic.is_included_column = 0
JOIN sys.columns c
       ON c.object_id = ic.object_id AND c.column_id = ic.column_id
WHERE o.type = 'U' AND o.is_ms_shipped = 0 AND i.type > 0 {f}
ORDER BY s.name, o.name, i.index_id, ic.key_ordinal""".strip(), p)

    if vue == "fk":
        clauses, p = [], []
        if args.get("schema"):
            clauses.append("AND (ss.name = ? OR sr.name = ?)")
            p += [str(args["schema"])] * 2
        if args.get("table"):
            clauses.append("AND (os.name LIKE ? OR orf.name LIKE ?)")
            p += [str(args["table"])] * 2
        return (f"""
SELECT fk.name AS contrainte,
       ss.name AS schema_source, os.name AS table_source,
       cs.name AS colonne_source,
       sr.name AS schema_cible, orf.name AS table_cible,
       cr.name AS colonne_cible,
       fkc.constraint_column_id AS ordre,
       fk.delete_referential_action_desc AS sur_suppression,
       fk.is_disabled AS desactivee, fk.is_not_trusted AS non_verifiee
FROM sys.foreign_keys fk
JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id = fk.object_id
JOIN sys.objects os ON os.object_id = fk.parent_object_id
JOIN sys.schemas ss ON ss.schema_id = os.schema_id
JOIN sys.columns cs
       ON cs.object_id = fkc.parent_object_id
      AND cs.column_id = fkc.parent_column_id
JOIN sys.objects orf ON orf.object_id = fk.referenced_object_id
JOIN sys.schemas sr ON sr.schema_id = orf.schema_id
JOIN sys.columns cr
       ON cr.object_id = fkc.referenced_object_id
      AND cr.column_id = fkc.referenced_column_id
WHERE 1 = 1 {' '.join(clauses)}
ORDER BY ss.name, os.name, fk.name, fkc.constraint_column_id""".strip(), p)

    if vue == "dependances":
        portee = str(args.get("portee") or "inter_base").lower()
        if portee not in ("inter_base", "toutes"):
            raise ValueError("« portee » vaut « inter_base » ou « toutes »")
        externe = ("AND (d.referenced_server_name IS NOT NULL OR "
                   "(d.referenced_database_name IS NOT NULL AND "
                   "d.referenced_database_name <> DB_NAME()))"
                   if portee == "inter_base" else "")
        return (f"""
SELECT DISTINCT s.name AS schema_objet, o.name AS objet,
       o.type_desc AS type_objet,
       d.referenced_server_name AS serveur_ref,
       d.referenced_database_name AS base_ref,
       d.referenced_schema_name AS schema_ref,
       d.referenced_entity_name AS entite_ref
FROM sys.sql_expression_dependencies d
JOIN sys.objects o ON o.object_id = d.referencing_id
JOIN sys.schemas s ON s.schema_id = o.schema_id
WHERE o.is_ms_shipped = 0 AND d.referenced_entity_name IS NOT NULL {externe}
ORDER BY s.name, o.name""".strip(), [])

    if vue == "synonymes":
        return ("""
SELECT s.name AS [schema], sy.name AS synonyme, sy.base_object_name AS cible
FROM sys.synonyms sy
JOIN sys.schemas s ON s.schema_id = sy.schema_id
ORDER BY s.name, sy.name""".strip(), [])

    if vue == "routines":
        clause, p = "", []
        if args.get("schema"):
            clause, p = "AND s.name = ?", [str(args["schema"])]
        return (f"""
SELECT s.name AS [schema], o.name AS objet, o.type_desc AS type_objet,
       o.modify_date AS modifiee_le,
       LEN(m.definition) AS taille_code,
       OBJECT_SCHEMA_NAME(o.parent_object_id) AS schema_parent,
       OBJECT_NAME(o.parent_object_id) AS table_parente
FROM sys.objects o
JOIN sys.schemas s ON s.schema_id = o.schema_id
LEFT JOIN sys.sql_modules m ON m.object_id = o.object_id
WHERE o.type IN ('V', 'P', 'FN', 'IF', 'TF', 'TR')
  AND o.is_ms_shipped = 0 {clause}
ORDER BY s.name, o.type_desc, o.name""".strip(), p)

    # definition
    schema, objet = args.get("schema"), args.get("objet") or args.get("table")
    if not schema or not objet:
        raise ValueError("« definition » exige « schema » et « objet »")
    return ("""
SELECT s.name AS [schema], o.name AS objet, o.type_desc AS type_objet,
       m.definition AS definition
FROM sys.objects o
JOIN sys.schemas s ON s.schema_id = o.schema_id
JOIN sys.sql_modules m ON m.object_id = o.object_id
WHERE s.name = ? AND o.name = ?""".strip(), [str(schema), str(objet)])


def texte_avec_parametres(sql: str, params: Sequence) -> str:
    """La requête telle qu'on la MONTRE au validateur : paramètres en clair.

    Affichage seulement — l'exécution, elle, garde les paramètres liés.
    """
    if not params:
        return sql
    morceaux = sql.split("?")
    if len(morceaux) != len(params) + 1:
        return sql + "\n-- paramètres : " + ", ".join(repr(p) for p in params)
    out = [morceaux[0]]
    for p, suite in zip(params, morceaux[1:]):
        out.append("N'" + str(p).replace("'", "''") + "'")
        out.append(suite)
    return "".join(out)


__all__ = ["Parametres", "Resultat", "Executeur", "VUES", "BASES_SYSTEME",
           "MAX_CATALOGUE", "requete_catalogue", "texte_avec_parametres",
           "drivers_disponibles", "choisir_driver", "lire_env", "nom_cite"]
