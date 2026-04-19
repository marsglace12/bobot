"""
Dofus Féca Bot — Boucle principale
Donjon Bouftou en boucle.

Cycle complet d'une salle :
  1. Détecter la salle (template matching sur le décor)
  2. Trouver le monstre déclencheur (template matching sur le sprite)
  3. Clic droit → "Attaquer"
  4. Phase de placement : clic sur la cellule → clic "Prêt"
  5. Attendre son tour → séquence prédéfinie → auto-attaque → passer si hors portée
  6. Fermer la fenêtre de loot
  7. Détecter la salle suivante, répéter

Cycle complet d'un run :
  Navigation → donjon → N salles → potion de rappel → banque → recommencer

Usage :
  python main.py          # lance le bot
  python main.py --dry    # simule sans cliquer
"""

import sys
import time
import json
import logging
import argparse
from pathlib import Path

from bot.screen import WindowManager, ScreenCapture, TemplateMatcher, CoordinateReader
from bot.combat import CombatManager, load_all_sequences
from bot.navigation import Navigator
from bot.bank import BankManager, BANK_CFG_PATH
from bot import input as inp

# ── Logging ──────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("bot.log", encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)

SETTINGS_PATH = Path("config/settings.json")


def load_config() -> dict:
    with open(SETTINGS_PATH, encoding="utf-8") as f:
        return json.load(f)


# ── Détection de la salle courante ───────────────────────────────────────────

class RoomDetector:
    """Identifie la salle courante par template matching sur le décor statique.

    Pendant la détection, maintient la touche 'e' enfoncée pour cacher les
    joueurs/monstres qui pourraient fausser la reconnaissance.
    """

    HIDE_KEY = "e"
    HIDE_DELAY = 0.25  # pause après press, avant screenshot

    def __init__(self, sequences: dict):
        self.sequences = sequences
        self.capture = ScreenCapture()
        self.matcher = TemplateMatcher()

    def _capture_hidden(self):
        """Screenshot avec la touche 'e' maintenue pour cacher les entités."""
        inp.hold_key(self.HIDE_KEY)
        try:
            time.sleep(self.HIDE_DELAY)
            return self.capture.grab_cv2()
        finally:
            inp.release_key(self.HIDE_KEY)

    def detect(self, threshold: float = 0.60) -> str | None:
        if not self.sequences:
            return None
        screen = self._capture_hidden()
        result = self.matcher.find_best_from_sequences(screen, self.sequences, threshold)
        if result:
            log.info(f"Salle reconnue : '{result[0]}' (score={result[1]:.2f})")
            return result[0]
        log.warning("Salle non reconnue par template matching")
        return None

    def wait_for_room(self, room_name: str, timeout: float = 15) -> bool:
        """Attend qu'une salle spécifique soit détectée (utile après transition)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.detect() == room_name:
                return True
            time.sleep(0.3)
        return False

    def wait_for_any_room(self, timeout: float = 20) -> str | None:
        """Attend qu'une salle quelconque soit reconnue."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            name = self.detect()
            if name:
                return name
            time.sleep(0.3)
        log.warning(f"Aucune salle reconnue après {timeout}s")
        return None

    def wait_for_different_room(self, current_room: str, timeout: float = 10.0) -> str | None:
        """Attend qu'une salle DIFFÉRENTE de current_room soit détectée.
        Utile après une séquence de navigation pour switcher dès que la nouvelle
        map apparaît, sans attendre de délai fixe.
        """
        deadline = time.time() + timeout
        log.info(f"Attente changement de map (actuelle : '{current_room}')...")
        while time.time() < deadline:
            name = self.detect()
            if name and name != current_room:
                log.info(f"Nouvelle salle détectée : '{name}'")
                return name
            time.sleep(0.3)
        log.warning(f"Pas de changement de map après {timeout}s")
        return None


# ── Bot principal ─────────────────────────────────────────────────────────────

class DungeonBot:
    def __init__(self, cfg: dict, dry_run: bool = False):
        self.cfg = cfg
        self.dry_run = dry_run

        self.window    = WindowManager(cfg["window"]["title_contains"])
        self.combat    = CombatManager(cfg)
        self.navigator = Navigator(cfg)
        self.bank      = BankManager()   # config dans data/bank_config.json
        self.capture   = ScreenCapture()

        self.sequences = load_all_sequences()
        self.detector  = RoomDetector(self.sequences)

        if dry_run:
            log.info("MODE DRY-RUN — aucun clic ne sera effectué")

    # ── Vérifications avant démarrage ────────────────────────────────────────

    def _check_config(self) -> bool:
        errors   = []
        warnings = []

        if not self.sequences:
            errors.append(
                "Aucune salle configurée. "
                "Lancez recorder.py et configurez les salles du donjon."
            )

        rx, ry = self.cfg["combat"].get("ready_button", [0, 0])
        if rx == 0 and ry == 0:
            errors.append("Bouton 'Prêt' non configuré (Calibration UI dans recorder.py)")

        lx, ly = self.cfg["loot"].get("close_button", [0, 0])
        if lx == 0 and ly == 0:
            errors.append("Bouton fermeture loot non configuré (Calibration UI)")

        px, py = self.cfg["navigation"].get("recall_potion_slot", [0, 0])
        if px == 0 and py == 0:
            warnings.append("Potion de rappel non configurée — sortie du donjon désactivée")

        for room_name, room in self.sequences.items():
            rtype = room.get("room_type", "combat")
            if rtype == "farm":
                if not room.get("fights_before_move"):
                    warnings.append(f"Salle '{room_name}' : fights_before_move non configuré (défaut=1)")
                if not room.get("move_sequence"):
                    warnings.append(f"Salle '{room_name}' : move_sequence vide (pas de déplacement post-farm)")

        if errors:
            log.error("=== CONFIGURATION INCOMPLÈTE ===")
            for e in errors:
                log.error(f"  ✗ {e}")
            return False
        for w in warnings:
            log.warning(f"  ⚠ {w}")
        return True

    # ── Un combat dans une salle ──────────────────────────────────────────────

    def _start_and_fight(self, room: dict, fast_end: bool = False) -> bool:
        """Lance un combat et le mène à terme (retry si monstre pris).
        Si fast_end=True (farm), skip l'attente loot pour enchaîner vite.
        Retourne True si le combat s'est bien déroulé.
        """
        name = room.get("room_name", "?")
        # Activer l'ensemble (combat/pm) une seule fois avant les tentatives
        self.combat.activate_room_set(room)

        max_attempts = 5
        for attempt in range(1, max_attempts + 1):
            started = self.combat.start_combat(room)
            if started:
                break
            log.warning(f"Tentative {attempt}/{max_attempts} échouée — attente 2s puis réessai")
            time.sleep(2.0)
        else:
            log.error(f"Impossible de lancer le combat dans '{name}' après {max_attempts} tentatives")
            return False
        self.combat.run_full_fight(room, fast_end=fast_end)

        # Incrémenter le compteur banque seulement si c'est la salle déclenchante
        if name == self.bank.trigger_room():
            count = self.bank.increment()
            target = self.bank._get_target()
            log.info(f"Salle déclenchante '{name}' terminée — {count}/{target} donjons")

        return True

    def _fight_room(self, room: dict) -> bool:
        """Gère le cycle complet d'une salle selon son type.

        Types supportés :
          - combat : un seul combat (recherche monstre → combat → loot)
          - click  : séquence de clics simple sans combat
          - farm   : N combats sur la même map puis séquence de déplacement
        """
        name      = room.get("room_name", "?")
        room_type = room.get("room_type", "combat")
        log.info(f"--- Salle '{name}' ({room_type}) ---")

        if self.dry_run:
            log.info(f"[DRY] Simulation salle '{name}'")
            time.sleep(1)
        elif room_type == "click":
            self.combat.execute_click_sequence(room)
        elif room_type == "farm":
            fights = room.get("fights_before_move", 1)
            log.info(f"Mode farm : {fights} combat(s) avant déplacement")

            for fight_num in range(1, fights + 1):
                log.info(f"  Farm combat {fight_num}/{fights}")
                if not self._start_and_fight(room, fast_end=True):
                    log.error(f"  Farm combat {fight_num} échoué — arrêt de la séquence farm")
                    return False

                # Vérifier si on doit aller à la banque après ce combat
                if self.bank.should_go_to_bank():
                    log.info("=== Seuil banque atteint — retour en banque ===")
                    self.bank.execute_bank_sequence()
                    return True  # Sortir du farm pour que le run recommence

                if fight_num < fights:
                    delay = room.get("delay_between_fights", 2.5)
                    log.info(f"  Attente {delay}s avant prochain combat")
                    time.sleep(delay)

            # Exécuter la séquence de déplacement après les N combats
            move_seq = room.get("move_sequence", [])
            if move_seq:
                log.info(f"  Déplacement post-farm ({len(move_seq)} action(s))")
                self.combat.execute_click_sequence({"actions": move_seq, "room_name": f"{name}_move"})
                move_delay = room.get("delay_after_move", 5.0)
                log.info(f"  Attente {move_delay}s après déplacement (chargement map)")
                time.sleep(move_delay)
            else:
                log.info("  Pas de séquence de déplacement configurée")
        else:
            if not self._start_and_fight(room):
                return False

        return True

    # ── Un run complet du donjon ──────────────────────────────────────────────

    def _run_one_dungeon(self, run_number: int):
        log.info(f"{'='*55}")
        log.info(f"  DONJON RUN #{run_number}")
        log.info(f"{'='*55}")

        # Naviguer jusqu'au donjon
        nav_in = self.cfg["dungeon"].get("nav_to_dungeon", "")
        if nav_in:
            log.info(f"Navigation → donjon ({nav_in})")
            if not self.dry_run:
                self.navigator.follow(nav_in)

        # Enchaîner les salles
        rooms_order = self.cfg["dungeon"].get("rooms_order", [])

        if rooms_order:
            # Ordre explicite configuré
            for room_name in rooms_order:
                if room_name not in self.sequences:
                    log.warning(f"Salle '{room_name}' non trouvée dans les séquences — skip")
                    continue
                self._fight_room(self.sequences[room_name])
                time.sleep(2.0)  # attendre la transition de salle
        else:
            # Détection automatique de la salle courante
            log.info("Aucun ordre de salles configuré — détection automatique")
            rooms_done = 0
            max_rooms = 15
            last_room = None

            while rooms_done < max_rooms:
                # Si on vient d'une salle connue, attendre un changement de map
                # (plus rapide qu'un délai fixe). Sinon, détection classique.
                if last_room:
                    room_name = self.detector.wait_for_different_room(last_room, timeout=15)
                    if not room_name:
                        log.info("Aucun changement de map détecté — fin du donjon probable")
                        break
                else:
                    room_name = self.detector.wait_for_any_room(timeout=20)
                    if not room_name:
                        log.info("Aucune salle détectée — fin du donjon probable")
                        break

                self._fight_room(self.sequences[room_name])
                rooms_done += 1
                last_room = room_name

        # Sortie : potion de rappel (si configurée)
        px, py = self.cfg["navigation"].get("recall_potion_slot", [0, 0])
        if px != 0 or py != 0:
            log.info("Fin du donjon — potion de rappel")
            if not self.dry_run:
                self.navigator.use_recall_potion()
        else:
            log.info("Fin du donjon — pas de potion de rappel configurée, on continue")

        # Banque : si le compteur atteint la cible → séquence banque complète
        if not self.dry_run and self.bank.should_go_to_bank():
            log.info("=== Retour en banque ===")
            self.bank.execute_bank_sequence()
        else:
            log.info(f"Pas encore le moment d'aller à la banque "
                     f"({self.bank.get_count()}/{self.bank._get_target()})")

    # ── Boucle infinie ────────────────────────────────────────────────────────

    def run(self):
        log.info("Démarrage du bot Dofus Féca — Donjon Bouftou")

        if not self._check_config():
            log.error("Corrigez la configuration puis relancez.")
            return

        log.info("Mise au premier plan de la fenêtre Dofus (sans redimensionnement)")
        if not self.dry_run:
            try:
                self.window.focus()
            except RuntimeError as e:
                log.error(str(e))
                return

        log.info("Bot prêt. Ctrl+C pour arrêter. Démarrage dans 3s...")
        time.sleep(3)

        run_count = 0
        try:
            while True:
                run_count += 1
                try:
                    self._run_one_dungeon(run_count)
                except Exception as e:
                    log.error(f"Erreur run #{run_count} : {e}", exc_info=True)
                    log.info("Pause 5s avant de réessayer...")
                    time.sleep(5)
                time.sleep(1)
        except KeyboardInterrupt:
            log.info(f"\nBot arrêté. Runs effectués : {run_count}")


# ── Point d'entrée ────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Dofus Féca Bot")
    parser.add_argument("--dry", action="store_true", help="Simulation sans clics")
    args = parser.parse_args()
    cfg = load_config()
    DungeonBot(cfg, dry_run=args.dry).run()


if __name__ == "__main__":
    main()
