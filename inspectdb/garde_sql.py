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
"""La garde de LECTURE SEULE — la validation mécanique d'une requête.

Elle passe AVANT la validation humaine et ne la remplace pas : elle écarte ce
qu'aucun humain ne devrait avoir à refuser (une écriture, un lot de plusieurs
instructions, une lecture de secrets). L'instance est une base de production ;
une requête rédigée par un modèle n'y entre que si elle est une seule
instruction SELECT.

Le principe : on retire d'abord tout ce qui n'est PAS du code — commentaires,
chaînes, identifiants entre crochets ou guillemets — puis on cherche les mots
interdits dans ce qui reste. Chercher dans le texte brut refuserait
`WHERE libelle = 'DELETE'` et, pire, laisserait passer un mot caché derrière
un commentaire.
"""

from __future__ import annotations

import re

# Tout ce qui écrit, exécute, change de contexte ou ouvre une autre source.
# `INTO` y figure : `SELECT … INTO t` CRÉE une table.
INTERDITS = (
    "INSERT", "UPDATE", "DELETE", "MERGE", "TRUNCATE", "DROP", "ALTER",
    "CREATE", "EXEC", "EXECUTE", "GRANT", "REVOKE", "DENY", "BACKUP",
    "RESTORE", "SHUTDOWN", "DBCC", "USE", "INTO", "OPENROWSET", "OPENQUERY",
    "OPENDATASOURCE", "OPENXML", "WAITFOR", "KILL", "RECONFIGURE", "BULK",
    "DECLARE", "SET", "BEGIN", "COMMIT", "ROLLBACK", "SAVE", "GO", "PRINT",
    "RAISERROR", "THROW", "CHECKPOINT", "READTEXT", "WRITETEXT", "UPDATETEXT",
)

# Ce qui se LIT mais ne doit pas sortir de l'instance : empreintes de mots de
# passe, secrets de serveurs liés. `NEXT VALUE FOR` est là pour une autre
# raison : c'est un SELECT qui ÉCRIT (il consomme une séquence).
SECRETS = (
    r"\bsql_logins\b", r"\bsyslogins\b", r"\bsysxlogins\b",
    r"\blinked_logins\b", r"\bcredentials\b", r"\bdatabase_scoped_credentials\b",
    r"\bLOGINPROPERTY\b", r"\bPWDCOMPARE\b", r"\bPWDENCRYPT\b",
    r"\bpassword_hash\b", r"\bNEXT\s+VALUE\s+FOR\b",
    r"\bsymmetric_keys\b", r"\basymmetric_keys\b", r"\bcertificates\b",
    r"\bDECRYPTBY\w*\b", r"\bkey_encryptions\b",
)

_RE_INTERDIT = re.compile(r"\b(" + "|".join(INTERDITS) + r")\b", re.I)
_RE_SECRET = re.compile("|".join(SECRETS), re.I)


class Verdict:
    """Ce que la garde a conclu. `ok` faux porte toujours un `motif`."""

    def __init__(self, ok: bool, motif: str = "", sql: str = ""):
        self.ok, self.motif, self.sql = ok, motif, sql

    def __bool__(self) -> bool:
        return self.ok

    def __repr__(self) -> str:
        return f"Verdict(ok={self.ok}, motif={self.motif!r})"


def squelette(sql: str) -> tuple[str, str]:
    """Le code seul : commentaires, chaînes et identifiants cités retirés.

    Rend `(squelette, erreur)`. Une chaîne ou un commentaire non refermé est
    une erreur : on ne devine pas où le code reprend.
    """
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        deux = sql[i:i + 2]
        if deux == "--":
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
        elif deux == "/*":
            # Les commentaires de bloc S'IMBRIQUENT en T-SQL.
            profondeur, i = 1, i + 2
            while i < n and profondeur:
                if sql[i:i + 2] == "/*":
                    profondeur, i = profondeur + 1, i + 2
                elif sql[i:i + 2] == "*/":
                    profondeur, i = profondeur - 1, i + 2
                else:
                    i += 1
            if profondeur:
                return "", "commentaire /* non refermé"
            out.append(" ")
        elif c == "'":
            i += 1
            while True:
                j = sql.find("'", i)
                if j < 0:
                    return "", "chaîne de caractères non refermée"
                if sql[j:j + 2] == "''":        # apostrophe doublée
                    i = j + 2
                    continue
                i = j + 1
                break
            out.append(" '' ")
        elif c == "[":
            i += 1
            while True:
                j = sql.find("]", i)
                if j < 0:
                    return "", "identifiant [ non refermé"
                if sql[j:j + 2] == "]]":
                    i = j + 2
                    continue
                i = j + 1
                break
            out.append(" ident ")
        elif c == '"':
            j = sql.find('"', i + 1)
            if j < 0:
                return "", 'identifiant " non refermé'
            i = j + 1
            out.append(" ident ")
        else:
            out.append(c)
            i += 1
    return "".join(out), ""


def analyser(sql: str) -> Verdict:
    """La requête est-elle UNE instruction de lecture ? Rend un `Verdict`.

    `Verdict.sql` est la requête telle qu'elle sera exécutée (point-virgule
    final retiré) — c'est elle qu'on montre au validateur.
    """
    brut = (sql or "").strip()
    while brut.endswith(";"):
        brut = brut[:-1].rstrip()
    if not brut:
        return Verdict(False, "requête vide")

    code, erreur = squelette(brut)
    if erreur:
        return Verdict(False, erreur, brut)
    if ";" in code:
        return Verdict(False, "plusieurs instructions (« ; ») — une seule "
                              "requête SELECT par demande", brut)

    premier = re.match(r"\s*\(*\s*([A-Za-z_]+)", code)
    if not premier or premier.group(1).upper() not in ("SELECT", "WITH"):
        return Verdict(False, "la requête doit commencer par SELECT ou WITH",
                       brut)

    m = _RE_INTERDIT.search(code)
    if m:
        return Verdict(False, f"mot interdit en lecture seule : "
                              f"{m.group(1).upper()}", brut)
    m = _RE_SECRET.search(code)
    if m:
        return Verdict(False, f"accès refusé à un objet sensible ou à effet "
                              f"de bord : {m.group(0)}", brut)
    return Verdict(True, "", brut)


def lit_des_donnees(sql: str) -> bool:
    """Indice pour le validateur : la requête sort-elle du catalogue système ?

    Vrai dès qu'un FROM/JOIN désigne autre chose que `sys.` ou
    `INFORMATION_SCHEMA.`. Ce n'est qu'un INDICE d'affichage — il ne décide de
    rien, et dans le doute il répond vrai.
    """
    code, erreur = squelette(sql or "")
    if erreur:
        return True
    cibles = re.findall(r"\b(?:FROM|JOIN|APPLY)\s+([^\s(),]+)", code, re.I)
    if not cibles:
        return False
    for cible in cibles:
        bas = cible.lower()
        if not re.search(r"(^|\.)(sys|information_schema)\.", bas):
            return True
    return False


# ----------------------------------------------------------------------
# « Que des agrégats » — ce qui peut se passer de la validation de la requête
# ----------------------------------------------------------------------
# STRING_AGG n'y est PAS : c'est un agrégat qui rend les lignes elles-mêmes.
AGREGATS = ("COUNT", "COUNT_BIG", "SUM", "AVG", "MIN", "MAX", "STDEV",
            "STDEVP", "VAR", "VARP", "APPROX_COUNT_DISTINCT")

# Ce qui peut HABILLER un agrégat sans rien lire de plus : conversions,
# arrondis, garde contre la division par zéro, écart entre deux dates.
_HABILLAGE = {
    "AS", "CAST", "CONVERT", "TRY_CAST", "TRY_CONVERT", "NULLIF", "ISNULL",
    "COALESCE", "ROUND", "ABS", "FLOOR", "CEILING", "DATEDIFF", "YEAR",
    "MONTH", "DAY", "HOUR", "MINUTE", "SECOND",
    "INT", "BIGINT", "SMALLINT", "TINYINT", "DECIMAL", "NUMERIC", "FLOAT",
    "REAL", "MONEY", "DATE", "DATETIME", "DATETIME2", "VARCHAR", "NVARCHAR",
    "CHAR", "NCHAR",
}
_RE_AGREGAT = re.compile(r"\b(" + "|".join(AGREGATS) + r")\s*\(", re.I)
_RE_MOT = re.compile(r"[A-Za-z_#$][\w#$]*")
_RE_TETE = re.compile(r"\s*(?:(?:ALL|DISTINCT)\b\s*)?"
                      r"(?:TOP\s*(?:\(\s*\d+\s*\)|\d+)\s*)?", re.I)
_JETON = "\x00"            # tient la place d'un appel d'agrégat


def _listes_select(code: str) -> list:
    """Les listes de sélection du PREMIER niveau (hors parenthèses) : ce que
    la requête rend. Une requête sans FROM n'agrège rien : liste vide."""
    listes, profondeur, debut = [], 0, None
    for m in re.finditer(r"[()]|\b[A-Za-z_]\w*\b", code):
        mot = m.group(0)
        if mot == "(":
            profondeur += 1
        elif mot == ")":
            profondeur -= 1
        elif profondeur == 0 and mot.upper() == "SELECT":
            if debut is not None:
                return []
            debut = m.end()
        elif profondeur == 0 and mot.upper() == "FROM" and debut is not None:
            listes.append(code[debut:m.start()])
            debut = None
    return [] if debut is not None else listes


def _sans_agregats(liste: str) -> str:
    """Remplace chaque appel d'agrégat, parenthèses comprises, par un jeton.
    Rend "" si une parenthèse ne se referme pas."""
    out, i = [], 0
    while True:
        m = _RE_AGREGAT.search(liste, i)
        if not m:
            return "".join(out) + liste[i:]
        out.append(liste[i:m.start()])
        profondeur, j = 1, m.end()
        while j < len(liste) and profondeur:
            profondeur += {"(": 1, ")": -1}.get(liste[j], 0)
            j += 1
        if profondeur:
            return ""
        out.append(_JETON)
        i = j


def _terme_agrege(terme: str) -> bool:
    """Un terme de la liste : des agrégats, leur habillage, des constantes,
    un alias — et RIEN d'autre (ni colonne nue, ni sous-requête, ni OVER)."""
    if _JETON not in terme:
        return False
    # L'alias final : `… AS n`, `… n`, `… AS [n]`, `… AS 'n'`.
    terme = re.sub(r"(?:\bAS\s+|(?<=[\x00)])\s*)(?:[A-Za-z_#$][\w#$]*|'')\s*$",
                   "", terme.rstrip(), flags=re.I)
    if any(m.group(0).upper() not in _HABILLAGE
           for m in _RE_MOT.finditer(terme)):
        return False
    return not re.search(r"[^\s\d.+\-*/%(),'\x00A-Za-z_#$]", terme)


def que_des_agregats(sql: str) -> bool:
    """La requête ne rend-elle QUE des agrégats (COUNT, SUM, MIN, MAX…) ?

    Jugé sur la liste de sélection de premier niveau : chaque terme doit être
    fait d'agrégats, et de rien qui laisse sortir une ligne ou une clé de
    regroupement. Sert à dispenser la REQUÊTE de validation humaine — le
    résultat, lui, reste validé. Dans le doute, répond faux.
    """
    verdict = analyser(sql)
    if not verdict or _JETON in verdict.sql:
        return False
    code, erreur = squelette(verdict.sql)
    if erreur or "@" in code:
        return False
    listes = _listes_select(code)
    if not listes:
        return False
    for liste in listes:
        liste = _sans_agregats(liste[_RE_TETE.match(liste).end():])
        termes, profondeur, debut = [], 0, 0
        for i, c in enumerate(liste):
            profondeur += {"(": 1, ")": -1}.get(c, 0)
            if c == "," and profondeur == 0:
                termes.append(liste[debut:i])
                debut = i + 1
        termes.append(liste[debut:])
        if not all(_terme_agrege(t) for t in termes):
            return False
    return True


__all__ = ["Verdict", "analyser", "squelette", "lit_des_donnees",
           "que_des_agregats", "INTERDITS", "AGREGATS"]
