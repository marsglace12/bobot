"""
Exécution des chemins de navigation enregistrés.
Chaque chemin est une séquence de clics (transitions de carte).

Les chemins peuvent avoir un champ "expected_coords" (ex: "15,-23") :
le bot vérifie via OCR que les coordonnées écran correspondent après navigation.
"""

import time
import json
import logging
from pathlib import Path
from bot import input as inp
from bot.screen import CoordinateReader

log = logging.getLogger(__name__)


class Navigator:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.nav_dir = Path("data/nav_paths")
        coord_region = tuple(cfg.get("combat", {}).get("coord_region", [0, 0, 400, 90]))
        self.coord_reader = CoordinateReader(region=coord_region)

    def _load_path(self, path_name: str) -> dict:
        p = self.nav_dir / f"{path_name}.json"
        if not p.exists():
            raise FileNotFoundError(
                f"Chemin de navigation introuvable: {p}\n"
                f"Enregistrez-le d'abord avec recorder.py"
            )
        with open(p) as f:
            return json.load(f)

    def follow(self, path_name: str):
        """Exécute un chemin enregistré.
        Si le chemin a un champ 'expected_coords', vérifie l'arrivée par OCR.
        """
        data = self._load_path(path_name)
        actions = data.get("actions", [])
        expected_coords = data.get("expected_coords")  # ex: "15,-23"
        map_load_wait = self.cfg["navigation"]["map_load_wait"]
        between_delay = self.cfg["navigation"]["between_click_delay"]

        log.info(f"Navigation: '{path_name}' ({len(actions)} actions)"
                 + (f" — destination attendue: [{expected_coords}]" if expected_coords else ""))

        for i, action in enumerate(actions):
            x, y = action["x"], action["y"]
            recorded_delay = action.get("delay", between_delay)
            wait_time = map_load_wait if recorded_delay > 1.0 else max(recorded_delay, between_delay)
            time.sleep(wait_time)
            log.debug(f"  Nav {i+1}/{len(actions)}: clic ({x}, {y})")
            inp.click(x, y)

        # Attente finale
        time.sleep(map_load_wait)

        # Vérification d'arrivée par coordonnées OCR
        if expected_coords:
            arrived = self._wait_for_coords(expected_coords, timeout=15)
            if arrived:
                log.info(f"Arrivée confirmée à [{expected_coords}]")
            else:
                log.warning(
                    f"Coordonnées attendues [{expected_coords}] non atteintes après "
                    f"{path_name} — le bot continue quand même"
                )
        else:
            log.info(f"Navigation '{path_name}' terminée (sans vérification de coordonnées)")

    def _wait_for_coords(self, expected_key: str, timeout: float = 15) -> bool:
        """Attend que les coordonnées OCR correspondent à expected_key ('X,Y')."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            current = self.coord_reader.read_as_key()
            if current == expected_key:
                return True
            time.sleep(0.8)
        return False

    def use_recall_potion(self):
        """Utilise la potion de rappel (slot configuré dans settings)."""
        x, y = self.cfg["navigation"]["recall_potion_slot"]
        if x == 0 and y == 0:
            log.warning(
                "Position potion de rappel non configurée dans settings.json "
                "(navigation.recall_potion_slot)"
            )
            return
        log.info("Utilisation potion de rappel")
        inp.right_click(x, y, post_delay=0.5)
        inp.click(x + 30, y + 20, post_delay=self.cfg["navigation"]["recall_wait"])
        log.info("Potion utilisée — attente du chargement")
