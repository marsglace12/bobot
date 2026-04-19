"""
Gestion du retour en banque après N donjons.

Flux :
  - À chaque fin de salle déclenchante (ex: "salle_fin"), incrémenter le compteur
  - Quand compteur >= dungeons_before_bank → exécuter la séquence banque + reset
"""

import json
import logging
import time
from pathlib import Path

from bot import input as inp

log = logging.getLogger(__name__)

BANK_CFG_PATH = Path("data/bank_config.json")
STATE_PATH    = Path("data/state.json")

_DEFAULT_CFG = {
    "trigger_room":         "salle_fin",
    "dungeons_before_bank": 5,
    "actions":              [],
}

_DEFAULT_STATE = {
    "dungeon_count": 0,
}


def _load_json(path: Path, default: dict) -> dict:
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return dict(default)


def _save_json(path: Path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


class BankManager:
    def __init__(self,
                 cfg_path: Path = BANK_CFG_PATH,
                 state_path: Path = STATE_PATH):
        self._cfg_path   = Path(cfg_path)
        self._state_path = Path(state_path)

    # ── Config ────────────────────────────────────────────────────────────────

    def load_cfg(self) -> dict:
        return _load_json(self._cfg_path, _DEFAULT_CFG)

    def save_cfg(self, cfg: dict):
        _save_json(self._cfg_path, cfg)

    # ── État (compteur) ───────────────────────────────────────────────────────

    def get_count(self) -> int:
        return _load_json(self._state_path, _DEFAULT_STATE).get("dungeon_count", 0)

    def _set_count(self, n: int):
        state = _load_json(self._state_path, _DEFAULT_STATE)
        state["dungeon_count"] = n
        # Nettoyer l'ancien champ s'il existe
        state.pop("fight_count", None)
        _save_json(self._state_path, state)

    def increment(self) -> int:
        """Incrémente le compteur de donjons terminés. Retourne la nouvelle valeur."""
        n = self.get_count() + 1
        self._set_count(n)
        target = self._get_target()
        log.info(f"Donjon terminé — compteur : {n}/{target}")
        return n

    def reset_count(self):
        self._set_count(0)
        log.info("Compteur de donjons remis à zéro")

    # ── Décision ──────────────────────────────────────────────────────────────

    def _get_target(self) -> int:
        return self.load_cfg().get("dungeons_before_bank", 5)

    def trigger_room(self) -> str:
        return self.load_cfg().get("trigger_room", "salle_fin")

    def should_go_to_bank(self) -> bool:
        target = self._get_target()
        count  = self.get_count()
        result = count >= target
        log.info(f"Retour banque ? {count}/{target} → {'OUI' if result else 'non'}")
        return result

    # ── Exécution de la séquence banque ───────────────────────────────────────

    def execute_bank_sequence(self):
        """Joue la séquence enregistrée pour aller à la banque.
        Pas de déplacement souris neutre entre les actions (inutile pour le trajet).
        """
        cfg     = self.load_cfg()
        actions = cfg.get("actions", [])
        if not actions:
            log.warning("Séquence banque vide — configurer dans l'onglet 'Retour banque'")
            return

        log.info(f"=== Séquence banque — {len(actions)} action(s) ===")
        for i, action in enumerate(actions):
            delay = action.get("delay", 0.5)
            time.sleep(max(delay, 0.1))
            atype = action.get("type", "click_absolute")

            if atype == "click_absolute":
                inp.click(action["x"], action["y"])
                log.debug(f"  {i+1} click ({action['x']}, {action['y']})")
            elif atype == "double_click":
                inp.double_click(action["x"], action["y"])
                log.debug(f"  {i+1} double_click ({action['x']}, {action['y']})")
            elif atype == "right_click":
                inp.right_click(action["x"], action["y"])
                log.debug(f"  {i+1} right_click ({action['x']}, {action['y']})")
            elif atype == "press_key":
                inp.press_key(action.get("key", ""))
                log.debug(f"  {i+1} press_key '{action.get('key')}'")
            elif atype == "hold_key_and_click":
                inp.hold_key_and_click(action.get("key", ""), action["x"], action["y"])
            elif atype == "hold_key_and_right_click":
                inp.hold_key_and_right_click(action.get("key", ""), action["x"], action["y"])
            else:
                log.warning(f"  {i+1} type inconnu '{atype}', skip")

        self.reset_count()
        log.info("=== Séquence banque terminée ===")
