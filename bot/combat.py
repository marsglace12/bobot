"""
Gestion du combat — flux complet :

  1. PRÉ-COMBAT   : détection YOLO du monstre → clic droit → "Attaquer"
  2. PLACEMENT    : clic sur la cellule de départ → clic "Prêt"
  3. COMBAT       : attendre son tour → séquence prédéfinie → auto-attaque
  4. POST-COMBAT  : fermer la fenêtre de loot
"""

import time
import logging
import json
from pathlib import Path

import numpy as np
import cv2

from bot.screen import ScreenCapture, TemplateMatcher, YOLODetector
from bot import input as inp

log = logging.getLogger(__name__)


class CombatManager:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.capture = ScreenCapture()
        self.matcher = TemplateMatcher()

        # YOLO
        yolo_cfg = cfg.get("yolo", {})
        yolo_path = yolo_cfg.get("model_path", "data/yolo/model/best.pt")
        yolo_conf = yolo_cfg.get("confidence", 0.5)
        self.yolo = YOLODetector(yolo_path, yolo_conf)
        if self.yolo.is_available:
            log.info("Détection YOLO activée")
        else:
            log.warning("Modèle YOLO non trouvé — entraînez un modèle dans le recorder")

    # ------------------------------------------------------------------
    # Détection d'état
    # ------------------------------------------------------------------

    def is_in_combat(self) -> bool:
        tpl = self.cfg["templates"]["in_combat"]
        if not Path(tpl).exists():
            log.debug("Template in_combat manquant — impossible de vérifier")
            return False
        return self.matcher.find(self.capture.grab_cv2(), tpl, 0.75) is not None

    def is_my_turn(self, confirm: bool = False) -> bool:
        """Détecte le portrait du joueur dans la timeline ET vérifie l'encadré orange."""
        tpl = self.cfg["templates"]["my_turn"]
        if not Path(tpl).exists():
            log.warning("Template my_turn manquant — is_my_turn() retourne True par défaut")
            return True

        screen = self.capture.grab_cv2()

        # 1. Trouver la position du portrait (seuil bas : on cherche juste où il est)
        pos = self.matcher.find(screen, tpl, threshold=0.65)
        if pos is None:
            log.debug("is_my_turn: portrait non trouvé sur l'écran")
            return False

        cx, cy = pos
        log.debug(f"is_my_turn: portrait trouvé à ({cx}, {cy}) — vérification orange")

        # 2. Vérifier la présence de l'encadré orange autour du portrait
        margin = self.cfg["combat"].get("my_turn_orange_margin", 20)
        tpl_img = cv2.imread(tpl)
        if tpl_img is None:
            return True
        th, tw = tpl_img.shape[:2]

        x1 = max(0, cx - tw // 2 - margin)
        y1 = max(0, cy - th // 2 - margin)
        x2 = min(screen.shape[1], cx + tw // 2 + margin)
        y2 = min(screen.shape[0], cy + th // 2 + margin)

        roi = screen[y1:y2, x1:x2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        low  = np.array([10, 150, 150])
        high = np.array([25, 255, 255])
        orange_pixels = int(cv2.inRange(hsv, low, high).sum() // 255)
        log.debug(f"is_my_turn: pixels orange autour du portrait = {orange_pixels}")

        threshold = self.cfg["combat"].get("my_turn_orange_pixels", 50)
        return orange_pixels >= threshold

    def _is_loot_window_open(self) -> bool:
        tpl = self.cfg["loot"]["window_template"]
        if not Path(tpl).exists():
            return False
        return self.matcher.find(self.capture.grab_cv2(), tpl, 0.75) is not None

    def is_combat_over(self, confirm_frames: int = 5, confirm_delay: float = 0.4) -> bool:
        """Retourne True si le combat est terminé.

        Deux indicateurs combinés :
        - Fenêtre de loot visible  → combat terminé à coup sûr (indicateur positif)
        - Template in_combat absent → confirmé sur N frames pour éviter les faux
          positifs dus aux animations de sorts / transitions de tour
        """
        # Indicateur positif : fenêtre de loot présente → fin certaine
        if self._is_loot_window_open():
            log.debug("is_combat_over: fenêtre de loot détectée → fin confirmée")
            return True

        # Indicateur négatif : template combat absent N fois de suite
        tpl = self.cfg["templates"]["in_combat"]
        if not Path(tpl).exists():
            return False

        for i in range(confirm_frames):
            if self.matcher.find(self.capture.grab_cv2(), tpl, 0.75) is not None:
                # Template encore visible → toujours en combat
                return False
            if i < confirm_frames - 1:
                time.sleep(confirm_delay)

        log.debug(f"is_combat_over: template absent {confirm_frames}x → fin confirmée")
        return True

    # ------------------------------------------------------------------
    # Phase 1 — Pré-combat : trouver le monstre et lancer le combat
    # ------------------------------------------------------------------

    def activate_room_set(self, room: dict):
        """Active l'ensemble configuré pour la salle (combat ou pm).
        À appeler UNE SEULE FOIS avant les tentatives de start_combat.
        """
        room_set = room.get("set", "none")
        if room_set not in ("combat", "pm"):
            return
        cfg_c = self.cfg["combat"]
        set_key = "set_combat_pos" if room_set == "combat" else "set_pm_pos"
        sx, sy = cfg_c.get(set_key, [0, 0])
        if sx and sy:
            log.info(f"Double-clic ensemble '{room_set}' ({sx}, {sy})")
            inp.double_click(sx, sy)
            time.sleep(0.5)
        else:
            log.warning(f"Ensemble '{room_set}' non configuré dans Calibration UI — skip")

    def start_combat(self, room: dict) -> bool:
        """Right-click sur le monstre déclencheur (détection YOLO) → clic 'Attaquer'.
        Si la salle a un 'set' (combat ou pm), double-clic sur la position avant
        la détection du monstre.
        Retourne True si le combat a bien démarré.
        """
        if not self.yolo.is_available:
            log.error("Modèle YOLO non disponible — impossible de détecter les monstres")
            return False

        cfg_c = self.cfg["combat"]
        search_region = cfg_c.get("grid_region")
        yolo_conf = self.cfg.get("yolo", {}).get("confidence", 0.5)
        scan_attempts = cfg_c.get("yolo_scan_attempts", 4)
        scan_interval = cfg_c.get("yolo_scan_interval", 0.6)

        log.info(f"Recherche YOLO (conf>={yolo_conf}, {scan_attempts} scan(s))...")

        pos = None
        for attempt in range(1, scan_attempts + 1):
            screen = self.capture.grab_cv2()
            pos = self.yolo.find_best_sprite(screen, threshold=yolo_conf,
                                              search_region=search_region)
            if pos:
                log.info(f"YOLO: monstre trouvé au scan {attempt}/{scan_attempts}")
                break
            log.info(f"YOLO scan {attempt}/{scan_attempts} — pas trouvé")
            if attempt < scan_attempts:
                time.sleep(scan_interval)

        if not pos:
            log.error("Monstre introuvable — combat non lancé")
            return False

        log.info(f"Monstre trouvé à {pos} — clic droit")
        inp.right_click(pos[0], pos[1], post_delay=0.5)

        # Attendre le bouton "Attaquer" OU l'écran de placement
        detected = self._wait_for_attack_or_placement(timeout=5.0)
        if detected is None:
            log.warning("Ni bouton 'Attaquer' ni écran de placement détecté — réessai")
            return False

        if detected == "placement":
            log.info("Écran de placement détecté — combat lancé")
            return True

        log.info("Bouton 'Attaquer' détecté — attente écran de placement")
        return self._wait_for_placement(timeout=10)

    def _wait_for_attack_or_placement(self, timeout: float = 5.0):
        """Attend le bouton 'Attaquer' OU l'écran de placement.
        Retourne 'attack' si bouton détecté, 'placement' si grille visible, None si timeout.
        """
        tpl_attack = self.cfg["templates"].get("attack_button", "")
        has_attack_tpl = tpl_attack and Path(tpl_attack).exists()

        deadline = time.time() + timeout
        while time.time() < deadline:
            # Vérifier si on est déjà en phase de placement
            if self.is_placement_screen():
                return "placement"

            # Vérifier le bouton Attaquer
            if has_attack_tpl:
                screen = self.capture.grab_cv2()
                if self.matcher.find(screen, tpl_attack, threshold=0.70) is not None:
                    return "attack"

            time.sleep(0.2)

        return None

    def _wait_for_attack_button(self, timeout: float = 2.5):
        """Attend l'apparition du bouton 'Attaquer' comme signal d'entrée en combat.
        Retourne True si détecté, None si timeout.
        Si le template n'est pas configuré, retourne True immédiatement (pas de vérification).
        """
        tpl = self.cfg["templates"].get("attack_button", "")
        if not tpl or not Path(tpl).exists():
            log.debug("Template attack_button non configuré — on continue sans vérification")
            time.sleep(0.5)
            return True

        deadline = time.time() + timeout
        while time.time() < deadline:
            screen = self.capture.grab_cv2()
            if self.matcher.find(screen, tpl, threshold=0.70) is not None:
                return True
            time.sleep(0.15)
        return None

    def is_placement_screen(self) -> bool:
        """Détecte l'écran de placement (grille avant Prêt)."""
        tpl = self.cfg["templates"].get("placement_screen", "")
        if not tpl or not Path(tpl).exists():
            log.debug("Template placement_screen manquant")
            return False
        return self.matcher.find(self.capture.grab_cv2(), tpl, 0.75) is not None

    def _wait_for_placement(self, timeout: float = 10) -> bool:
        """Attend l'écran de placement (grille visible après clic droit sur monstre)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.is_placement_screen():
                log.info("Phase de placement détectée — attente grille interactive")
                time.sleep(0.8)
                return True
            time.sleep(0.5)
        log.warning("Phase de placement non détectée dans le délai imparti")
        return False

    # ------------------------------------------------------------------
    # Phase 2 — Placement : se positionner sur la bonne cellule
    # ------------------------------------------------------------------

    def placement_phase(self, room: dict):
        """Clic sur la cellule de placement (si configurée) puis Espace pour valider."""
        placement = room.get("placement_cell")
        if placement:
            x, y = placement["x"], placement["y"]
            log.info(f"[placement_phase] Attente grille interactive...")
            time.sleep(1.5)
            log.info(f"[placement_phase] → clic cellule ({x}, {y})")
            inp.click(x, y, post_delay=0.8)
        else:
            log.info("[placement_phase] Pas de cellule — position par défaut")

        log.info("[placement_phase] → Espace (Prêt)")
        inp.press_key("space", post_delay=0.5)
        log.info("[placement_phase] Prêt validé")
        self._park()

    # ------------------------------------------------------------------
    # Phase 3 — Combat : attendre son tour
    # ------------------------------------------------------------------

    def end_turn(self):
        key = self.cfg["combat"].get("end_turn_key", "")
        if key:
            log.info(f"Fin de tour (touche '{key}')")
            inp.press_key(key, post_delay=0.4)
        else:
            x, y = self.cfg["combat"]["end_turn_button"]
            log.info("Fin de tour (clic bouton)")
            inp.click(x, y, post_delay=0.4)

    def wait_for_my_turn(self, timeout: float = None) -> bool:
        """Attend que ce soit notre tour. Retourne False si le combat se termine."""
        timeout = timeout or self.cfg["combat"]["turn_wait_timeout"]
        deadline = time.time() + timeout
        log.info("Attente de mon tour...")
        while time.time() < deadline:
            self._dismiss_game_menu()
            if self.is_combat_over():
                log.info("Combat terminé pendant l'attente du tour")
                return False
            if self.is_my_turn(confirm=True):
                log.info("C'est mon tour !")
                return True
            time.sleep(0.5)
        log.warning("Timeout en attendant mon tour")
        return False

    # ------------------------------------------------------------------
    # Phase 3 — Combat : séquence prédéfinie
    # ------------------------------------------------------------------

    def _park(self):
        """Déplace la souris en position neutre (haut-gauche) après un clic."""
        cfg_c = self.cfg["combat"]
        inp.park_mouse(
            x=cfg_c.get("neutral_mouse_x", 5),
            y=cfg_c.get("neutral_mouse_y", 5),
            wait=cfg_c.get("neutral_mouse_wait", 0.3),
        )

    def execute_sequence(self, room: dict):
        """Exécute les actions prédéfinies de la séquence.

        Types supportés :
          click_absolute      — clic fixe (x, y)
          right_click         — clic droit fixe (x, y)
          click_context_menu  — clic fixe sur menu contextuel
          press_key           — appui touche
          hold_key_and_click  — maintien touche + clic gauche
          hold_key_and_right_click — maintien touche + clic droit
        """
        actions = room.get("actions", [])
        log.info(f"Séquence '{room.get('room_name')}' — {len(actions)} actions")

        # Attendre que ce soit bien notre tour avant d'exécuter
        if not self.is_my_turn():
            log.info("Pas encore notre tour — attente...")
            result = self._wait_for_my_turn_or_combat_over()
            if result != "my_turn":
                log.info(f"Séquence annulée ({result})")
                return

        action_delay = self.cfg["combat"]["action_delay"]

        for i, action in enumerate(actions):
            if not self.is_in_combat():
                log.info("Combat terminé pendant la séquence")
                break

            delay = action.get("delay", action_delay)
            time.sleep(max(delay, 0.2))

            atype = action.get("type", "click_absolute")

            if atype == "wait_my_turn":
                log.info(f"  {i+1} ⏳ attente de mon tour...")
                self._wait_for_turn_end(timeout=5)
                result = self._wait_for_my_turn_or_combat_over()
                if result != "my_turn":
                    log.info(f"  Sortie de la séquence : {result}")
                    break
                log.info("  C'est à nouveau mon tour — suite de la séquence")
                continue

            if atype == "click_absolute":
                inp.click(action["x"], action["y"])
                log.debug(f"  {i+1} click_absolute ({action['x']}, {action['y']})")
                self._park()

            elif atype == "press_key":
                key = action.get("key", "")
                inp.press_key(key)
                log.debug(f"  {i+1} press_key '{key}'")

            elif atype == "click_context_menu":
                inp.click(action["x"], action["y"])
                log.debug(f"  {i+1} click_context_menu ({action['x']}, {action['y']})")
                self._park()

            elif atype == "right_click":
                inp.right_click(action["x"], action["y"])
                log.debug(f"  {i+1} right_click ({action['x']}, {action['y']})")
                self._park()

            elif atype == "hold_key_and_click":
                inp.hold_key_and_click(action.get("key", ""), action["x"], action["y"])
                log.debug(f"  {i+1} hold '{action.get('key')}' + clic G ({action['x']}, {action['y']})")
                self._park()

            elif atype == "hold_key_and_right_click":
                inp.hold_key_and_right_click(action.get("key", ""), action["x"], action["y"])
                log.debug(f"  {i+1} hold '{action.get('key')}' + clic D ({action['x']}, {action['y']})")
                self._park()

            else:
                log.warning(f"  {i+1} type inconnu '{atype}', skip")

    # ------------------------------------------------------------------
    # Phase 3 — Séquence fourbe (boucle de sorts)
    # ------------------------------------------------------------------

    def _is_stopped(self) -> bool:
        return getattr(self, "stop_event", None) and self.stop_event.is_set()

    def _dismiss_game_menu(self) -> bool:
        """Ferme le menu du jeu s'il est affiché (Échap appuyé par erreur).
        Retourne True si le menu a été détecté et fermé.
        """
        tpl = self.cfg["templates"].get("game_menu", "")
        if not tpl or not Path(tpl).exists():
            return False
        screen = self.capture.grab_cv2()
        if self.matcher.find(screen, tpl, threshold=0.75) is None:
            return False
        log.warning("Menu du jeu détecté — fermeture")
        cx, cy = self.cfg.get("game_menu", {}).get("cancel_button", [0, 0])
        if cx == 0 and cy == 0:
            log.warning("game_menu.cancel_button non configuré — appui Échap")
            inp.press_key("escape", post_delay=0.3)
        else:
            inp.click(cx, cy, post_delay=0.3)
        return True

    def _wait_for_turn_end(self, timeout: float = 15):
        """Attend que ce ne soit plus notre tour (après end_turn).
        Évite que la boucle fourbe démarre sur le même tour que la séquence.
        """
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.is_my_turn():
                log.debug("Tour terminé — passage à la boucle fourbe")
                return
            time.sleep(0.3)
        log.debug("_wait_for_turn_end timeout — on continue quand même")

    def _wait_for_my_turn_or_combat_over(self, poll_interval: float = 0.5, timeout: float = 120) -> str:
        """Attend en boucle jusqu'à 'my_turn' ou 'combat_over'.
        Retourne 'my_turn', 'combat_over', 'timeout' ou 'stopped'.

        Filet de secours : si après NOT_MY_TURN_TIMEOUT secondes on n'a toujours pas
        eu notre tour, on vérifie le template in_combat. S'il est absent
        (confirmé 3 fois de suite) → on est sorti du combat.
        """
        cfg_c = self.cfg["combat"]
        NOT_MY_TURN_TIMEOUT = cfg_c.get("not_my_turn_timeout", 60.0)

        wait_start = time.time()

        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._is_stopped():
                return "stopped"
            self._dismiss_game_menu()
            if self.is_combat_over():
                log.info("→ Fin de combat détectée")
                return "combat_over"
            if self.is_my_turn(confirm=True):
                stall_since = None
                wait_start = time.time()
                log.info("→ C'est mon tour")
                return "my_turn"

            now = time.time()

            # Filet : si trop longtemps sans mon tour, vérifier si on est
            # encore en combat (template in_combat absent = sorti du combat)
            if now - wait_start >= NOT_MY_TURN_TIMEOUT:
                log.info(f"  Filet timeout {NOT_MY_TURN_TIMEOUT}s — vérification template in_combat")
                out_of_combat = True
                for _ in range(3):
                    if self.is_in_combat():
                        out_of_combat = False
                        break
                    time.sleep(0.2)
                if out_of_combat:
                    log.info("→ Template in_combat absent 3x — on n'est plus en combat")
                    return "combat_over"
                # Toujours en combat, reset le timer pour recheck dans N secondes
                log.info("  Toujours en combat — on continue d'attendre")
                wait_start = now

            time.sleep(poll_interval)
        log.warning("Timeout — ni mon tour ni fin de combat détectés")
        return "timeout"

    def fourbe_loop(self, first_turn_ready: bool = False):
        """Boucle fourbe :
          Tour 1 : clic droit sur Tremblement → Vent Empoisonné → Puissance Sylvestre
          Tours suivants : passer le tour

        Si first_turn_ready=True, on est déjà sur notre tour (pas besoin d'attendre).
        """
        log.info("=== Séquence fourbe démarrée ===")
        cfg_c = self.cfg["combat"]

        # Positions des 3 sorts
        tremblement_pos   = cfg_c.get("tremblement_pos", [0, 0])
        vent_pos          = cfg_c.get("vent_empoisonne_pos", [0, 0])
        puissance_pos     = cfg_c.get("puissance_sylvestre_pos", [0, 0])

        spells = [
            ("Tremblement",        tremblement_pos),
            ("Vent Empoisonné",    vent_pos),
            ("Puissance Sylvestre", puissance_pos),
        ]

        # Vérifier que les 3 sorts sont configurés
        for name, pos in spells:
            if not pos[0] or not pos[1]:
                log.error(f"{name} non configuré dans settings.json — arrêt")
                return

        spell_delay = cfg_c.get("fourbe_spell_delay", 1.2)

        log.info(f"Sorts : {', '.join(n for n, _ in spells)}")
        log.info(f"Délai entre sorts : {spell_delay}s")

        # ── Tour 1 : lancer les 3 sorts fourbes ─────────────────────────
        if not first_turn_ready:
            log.info("--- Attente premier tour ---")
            state = self._wait_for_my_turn_or_combat_over()
            if state != "my_turn":
                log.info(f"Sortie avant séquence fourbe : {state}")
                return

        log.info("=== Tour 1 — Séquence fourbe ===")
        for i, (spell_name, pos) in enumerate(spells):
            if self._is_stopped():
                break
            log.info(f"  → [{i+1}/{len(spells)}] {spell_name} ({pos[0]}, {pos[1]})")
            inp.right_click(pos[0], pos[1], post_delay=spell_delay)
            log.info(f"  ✓ {spell_name} cliqué")

        if self.is_combat_over():
            log.info("Combat terminé après la séquence fourbe")
            return

        self.end_turn()

        # ── Tours suivants : passer le tour, relancer fourbe tous les N tours ─
        fourbe_repeat = cfg_c.get("fourbe_repeat_every", 7)
        turns_since_fourbe = 0
        turn = 1
        while True:
            if self._is_stopped():
                log.info("Arrêt demandé")
                break

            log.info(f"--- Attente tour #{turn + 1} ---")
            state = self._wait_for_my_turn_or_combat_over()
            if state in ("combat_over", "timeout", "stopped"):
                log.info(f"Sortie boucle : {state}")
                break

            turn += 1
            turns_since_fourbe += 1

            if turns_since_fourbe >= fourbe_repeat:
                log.info(f"=== Tour #{turn} — Relance séquence fourbe ({fourbe_repeat} tours écoulés) ===")
                for i, (spell_name, pos) in enumerate(spells):
                    if self._is_stopped():
                        break
                    log.info(f"  → [{i+1}/{len(spells)}] {spell_name} ({pos[0]}, {pos[1]})")
                    inp.right_click(pos[0], pos[1], post_delay=spell_delay)
                    log.info(f"  ✓ {spell_name} cliqué")
                turns_since_fourbe = 0
            else:
                log.info(f"=== Tour #{turn} — passage de tour ({turns_since_fourbe}/{fourbe_repeat}) ===")

            self.end_turn()

        log.info("=== Séquence fourbe terminée ===")

    # ------------------------------------------------------------------
    # Salle click : séquence simple sans combat
    # ------------------------------------------------------------------

    def execute_click_sequence(self, room: dict):
        """Exécute une séquence de clics simple (salle sans combat).
        Vérifie entre chaque action si une agression a lancé un combat,
        auquel cas gère le combat d'agression avant de reprendre la séquence.
        """
        actions = room.get("actions", [])
        name = room.get("room_name", "?")
        log.info(f"Salle click '{name}' — {len(actions)} action(s)")
        for i, action in enumerate(actions):
            # Vérifier si on a été agressé (écran de placement ou combat)
            if self.is_placement_screen() or self.is_in_combat():
                log.warning(f"⚠ Agression détectée pendant la séquence click '{name}' !")
                self.handle_aggression()
                log.info(f"Reprise de la séquence click '{name}' après agression")

            delay = action.get("delay", 0.4)
            time.sleep(max(delay, 0.1))
            atype = action.get("type", "click_absolute")
            if atype == "click_absolute":
                inp.click(action["x"], action["y"])
                log.debug(f"  {i+1} click ({action['x']}, {action['y']})")
            elif atype == "right_click":
                inp.right_click(action["x"], action["y"])
                log.debug(f"  {i+1} right_click ({action['x']}, {action['y']})")
            elif atype == "press_key":
                inp.press_key(action.get("key", ""))
                log.debug(f"  {i+1} press_key '{action.get('key')}'")
            elif atype == "hold_key_and_click":
                inp.hold_key_and_click(action.get("key", ""), action["x"], action["y"])
                log.debug(f"  {i+1} hold '{action.get('key')}' + clic G ({action['x']}, {action['y']})")
            elif atype == "hold_key_and_right_click":
                inp.hold_key_and_right_click(action.get("key", ""), action["x"], action["y"])
                log.debug(f"  {i+1} hold '{action.get('key')}' + clic D ({action['x']}, {action['y']})")
            else:
                log.warning(f"  {i+1} type inconnu '{atype}', skip")

        # Délai de fin configurable (attente après la dernière action)
        end_delay = self.cfg["combat"].get("click_sequence_end_delay", 1.0)
        if end_delay > 0:
            log.info(f"Salle click '{name}' — attente fin séquence {end_delay}s")
            time.sleep(end_delay)

        # Dernière vérification d'agression à la fin de la séquence
        if self.is_placement_screen() or self.is_in_combat():
            log.warning(f"⚠ Agression détectée en fin de séquence click '{name}' !")
            self.handle_aggression()

    def handle_aggression(self):
        """Gère un combat d'agression survenu pendant une séquence click.
        Séquence par défaut configurable dans settings.combat.aggression_sequence :
          - N tours d'attente (passe-tour)
          - Puis : vent empoisonné → tremblement → puissance sylvestre (clic droit)
          - Puis : full passe-tour jusqu'à la fin du combat
        """
        cfg_c = self.cfg["combat"]
        log.info("=== Début gestion agression ===")

        # Phase placement éventuelle : appuyer Espace pour passer
        if self.is_placement_screen():
            log.info("Agression : phase de placement → Espace")
            time.sleep(1.0)
            inp.press_key("space", post_delay=0.5)
            self._park()

        # Attendre le premier tour
        log.info("Agression : attente du premier tour...")
        if not self.wait_for_my_turn(timeout=120):
            log.info("Combat agression terminé avant le premier tour")
            self._end_combat(fast_end=False)
            return

        # Paramètres configurables
        idle_turns = cfg_c.get("aggression_idle_turns", 2)
        spell_delay = cfg_c.get("fourbe_spell_delay", 1.2)
        spells = [
            ("Vent Empoisonné",     cfg_c.get("vent_empoisonne_pos", [0, 0])),
            ("Tremblement",         cfg_c.get("tremblement_pos", [0, 0])),
            ("Puissance Sylvestre", cfg_c.get("puissance_sylvestre_pos", [0, 0])),
        ]

        # N premiers tours : passe-tour
        for turn in range(1, idle_turns + 1):
            if self.is_combat_over():
                log.info("Combat agression terminé pendant l'idle")
                self._end_combat(fast_end=False)
                return
            log.info(f"Agression tour idle {turn}/{idle_turns} — passe-tour")
            self.end_turn()
            state = self._wait_for_my_turn_or_combat_over()
            if state != "my_turn":
                log.info(f"Combat agression fini ({state})")
                self._end_combat(fast_end=False)
                return

        # Tour sorts : Vent Empoisonné → Tremblement → Puissance Sylvestre
        log.info("Agression — Lancement des sorts")
        for spell_name, pos in spells:
            if pos[0] and pos[1]:
                log.info(f"  → {spell_name} ({pos[0]}, {pos[1]})")
                inp.right_click(pos[0], pos[1], post_delay=spell_delay)
            else:
                log.warning(f"  {spell_name} non configuré — skip")

        if self.is_combat_over():
            log.info("Combat agression terminé après sorts")
            self._end_combat(fast_end=False)
            return

        self.end_turn()

        # Boucle passe-tour jusqu'à fin combat
        log.info("Agression — boucle passe-tour jusqu'à fin combat")
        while True:
            if self._is_stopped():
                break
            state = self._wait_for_my_turn_or_combat_over()
            if state in ("combat_over", "timeout", "stopped"):
                break
            self.end_turn()

        self._end_combat(fast_end=False)
        log.info("=== Fin gestion agression ===")

    # ------------------------------------------------------------------
    # Phase 4b — Popup montée de niveau
    # ------------------------------------------------------------------

    def dismiss_levelup(self):
        """Ferme la popup de montée de niveau si elle est présente."""
        tpl = self.cfg["templates"].get("levelup", "")
        if not tpl or not Path(tpl).exists():
            return

        screen = self.capture.grab_cv2()
        if self.matcher.find(screen, tpl, threshold=0.70) is None:
            return

        log.info("Popup montée de niveau détectée !")
        cx, cy = self.cfg.get("levelup", {}).get("close_button", [0, 0])
        if cx == 0 and cy == 0:
            log.warning("levelup.close_button non configuré — appui Echap")
            inp.press_key("escape", post_delay=0.5)
        else:
            inp.click(cx, cy, post_delay=0.5)

    # ------------------------------------------------------------------
    # Phase 4 — Post-combat : fermer la fenêtre de loot
    # ------------------------------------------------------------------

    def close_loot_window(self):
        """Détecte et ferme la fenêtre de loot après le combat."""
        loot_cfg = self.cfg["loot"]
        timeout = loot_cfg.get("wait_timeout", 8)
        deadline = time.time() + timeout

        log.info("Attente de la fenêtre de loot...")
        while time.time() < deadline:
            if self._is_loot_window_open():
                break
            time.sleep(0.4)
        else:
            # Pas de fenêtre détectée (template manquant ou pas de loot) →
            # on tente quand même le clic fermeture si configuré
            log.info("Fenêtre de loot non détectée — tentative de fermeture quand même")

        cx, cy = loot_cfg.get("close_button", [0, 0])
        if cx == 0 and cy == 0:
            log.warning("Bouton fermeture loot non configuré (loot.close_button) — appui Echap")
            inp.press_key("escape", post_delay=0.5)
        else:
            log.info(f"Fermeture loot ({cx}, {cy})")
            inp.click(cx, cy, post_delay=0.5)

    # ------------------------------------------------------------------
    # Point d'entrée : un combat complet
    # ------------------------------------------------------------------

    def _end_combat(self, fast_end: bool = False):
        """Fin de combat : dismiss levelup → fermer loot.
        Si fast_end=True (farm), ferme le loot sans attendre la détection.
        """
        self.dismiss_levelup()
        if fast_end:
            log.info("Fin rapide (farm) — fermeture loot")
            time.sleep(0.5)
            # Fermer le loot directement sans attendre la détection
            cx, cy = self.cfg["loot"].get("close_button", [0, 0])
            if cx and cy:
                inp.click(cx, cy, post_delay=0.3)
        else:
            self.close_loot_window()

    def run_full_fight(self, room: dict, fast_end: bool = False) -> bool:
        """Gère le cycle complet pour une salle :
        placement → séquence → boucle (passe tour OU fourbe) → fermer loot.
        Suppose qu'on est déjà en phase de placement quand cette méthode est appelée.

        - Salle avec séquence combat (actions) : joue la séquence puis passe tour
          jusqu'à fin de combat (pas de séquence fourbe automatique).
        - Salle sans séquence : lance la boucle fourbe.

        Si fast_end=True (mode farm), skip l'attente loot et ferme directement.
        Retourne True si le combat s'est bien terminé.
        """
        name = room.get("room_name", "?")
        log.info(f"=== Combat — salle '{name}' ===")

        # Placement
        self.placement_phase(room)

        # Attendre le début effectif du combat (fin de la phase de placement)
        if not self.wait_for_my_turn():
            log.info("Combat terminé avant le premier tour")
            self._end_combat(fast_end)
            return True

        # Séquence prédéfinie (optionnelle — seulement si la salle a des actions)
        actions = room.get("actions", [])
        if actions:
            log.info(f"Séquence de salle : {len(actions)} action(s)")
            self.execute_sequence(room)

            if self.is_combat_over():
                log.info("Combat terminé après la séquence")
                self._end_combat(fast_end)
                return True

            # Fin du tour de séquence
            self.end_turn()
            self._wait_for_turn_end()
            # Pas de fourbe : on passe juste les tours jusqu'à la fin du combat
            self.pass_turns_until_combat_over()
        else:
            log.info("Pas de séquence de salle — séquence fourbe directe")
            self.fourbe_loop(first_turn_ready=True)

        self._end_combat(fast_end)
        log.info(f"=== Fin combat salle '{name}' ===")
        return True

    def pass_turns_until_combat_over(self):
        """Passe simplement les tours jusqu'à la fin du combat.
        À chaque tour, si Tremblement ou Puissance Sylvestre sont disponibles
        (non grisés → échec critique ou sort non lancé), les relance.
        """
        log.info("=== Boucle passage de tour démarrée ===")
        turn = 0
        while True:
            if self._is_stopped():
                log.info("Arrêt demandé")
                break

            log.info(f"--- Attente tour #{turn + 1} ---")
            state = self._wait_for_my_turn_or_combat_over()
            if state in ("combat_over", "timeout", "stopped"):
                log.info(f"Sortie boucle : {state}")
                break

            turn += 1
            log.info(f"=== Tour #{turn} — passage de tour ===")

            # Fallback : relancer les sorts fourbes encore dispos (échec critique)
            self._cast_available_fourbe_spells()

            self.end_turn()

        log.info("=== Boucle passage de tour terminée ===")

    def _is_spell_available(self, pos: list) -> bool:
        """Vérifie si l'icône du sort à (x, y) est colorée (dispo) ou grisée (non dispo).

        Un sort dispo a des pixels à la fois saturés ET lumineux.
        Un sort grisé a des pixels assombris avec peu de saturation.
        On compte le ratio de pixels "colorés et lumineux" dans l'icône.
        """
        x, y = pos
        if not x or not y:
            return False
        cfg_c = self.cfg["combat"]
        size = cfg_c.get("spell_sample_radius", 12)
        screen = self.capture.grab_cv2()
        h, w = screen.shape[:2]
        x1 = max(0, x - size)
        y1 = max(0, y - size)
        x2 = min(w, x + size)
        y2 = min(h, y + size)
        roi = screen[y1:y2, x1:x2]
        if roi.size == 0:
            return False
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

        # Pixels "vifs" : saturés ET lumineux
        min_sat = cfg_c.get("spell_min_sat", 100)
        min_val = cfg_c.get("spell_min_val", 130)
        mask = cv2.inRange(hsv,
                           np.array([0,   min_sat, min_val]),
                           np.array([180, 255,     255]))
        vivid_ratio = float(mask.sum()) / (mask.size * 255.0)

        threshold = cfg_c.get("spell_available_min_vivid_ratio", 0.25)
        log.debug(f"  sort @({x},{y}) vivid_ratio={vivid_ratio:.3f} (seuil={threshold})")
        return vivid_ratio >= threshold

    def _cast_available_fourbe_spells(self):
        """Relance Tremblement + Puissance Sylvestre s'ils sont encore dispos.
        Fallback utile en cas d'échec critique — le sort reste dispo.
        """
        cfg_c = self.cfg["combat"]
        spells = [
            ("Tremblement",         cfg_c.get("tremblement_pos", [0, 0])),
            ("Puissance Sylvestre", cfg_c.get("puissance_sylvestre_pos", [0, 0])),
        ]
        spell_delay = cfg_c.get("fourbe_spell_delay", 1.2)
        for name, pos in spells:
            if not pos[0] or not pos[1]:
                continue
            if self._is_spell_available(pos):
                log.info(f"  → {name} dispo — relance (clic droit)")
                inp.right_click(pos[0], pos[1], post_delay=spell_delay)
            else:
                log.debug(f"  {name} indisponible (grisé)")


# ------------------------------------------------------------------
# Helpers de chargement
# ------------------------------------------------------------------

def load_all_sequences(sequences_dir: str = "data/sequences") -> dict:
    """Retourne un dict {room_name: room_dict}."""
    rooms = {}
    for p in Path(sequences_dir).glob("*.json"):
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        rooms[data["room_name"]] = data
    return rooms
