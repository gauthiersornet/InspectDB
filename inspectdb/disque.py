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
"""Écrire sans jamais laisser un fichier à moitié écrit.

On écrit à côté, on vide sur disque, on remplace d'un seul geste : une coupure
laisse soit l'ancien fichier, soit le nouveau, jamais un mélange. C'est ce qui
rend la reprise possible.

Sous Windows, le remplacement peut être REFUSÉ un instant (« Accès refusé »)
quand un antivirus ou l'indexeur tient le fichier ouvert : on réessaie, on ne
renonce pas — relevé au banc, pas supposé.
"""

from __future__ import annotations

import os
import time
from pathlib import Path


def ecrire_atomique(chemin: Path, texte: str, essais: int = 40) -> None:
    chemin = Path(chemin)
    tmp = chemin.with_name(chemin.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(texte)
        f.flush()
        os.fsync(f.fileno())
    for essai in range(essais):
        try:
            os.replace(tmp, chemin)
            return
        except PermissionError:
            if essai == essais - 1:
                raise
            time.sleep(0.05 * (1 + essai // 5))


__all__ = ["ecrire_atomique"]
