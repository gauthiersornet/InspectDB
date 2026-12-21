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
"""`python -m inspectdb [--simulation]` — ou `lancer.cmd`."""

import argparse
import logging

from . import coffre as coffres
from .ui import lancer


def main() -> None:
    p = argparse.ArgumentParser(
        prog="inspectdb",
        description="Cartographie fonctionnelle d'une instance SQL Server, "
                    "pilotée par Copilot M365, chaque requête et chaque "
                    "résultat validés par un humain.")
    p.add_argument("--simulation", action="store_true",
                   help="faux Copilot et fausse instance : pour découvrir "
                        "l'outil sans quota ni base")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    coffre = None
    if not args.simulation:
        # Les comptes d'accès viennent du COFFRE, et de lui seul. S'il n'y en
        # a pas, il est créé, vide, pour ce poste : son maître est
        # l'identifiant du poste, que la fenêtre des comptes affiche.
        coffre = coffres.par_defaut(creer_au_besoin=True)
        if coffre.fichier.is_file():
            _ok, motif = coffre.ouvrir()
            logging.getLogger("inspectdb").info("coffre : %s", motif)
    lancer(simulation=args.simulation, coffre=coffre)


if __name__ == "__main__":
    main()
