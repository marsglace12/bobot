import re
import cv2
import numpy as np
from PIL import ImageGrab
import win32gui
import win32con
import time
import logging
from pathlib import Path

log = logging.getLogger(__name__)

try:
    import pytesseract
    _OCR_AVAILABLE = True
except ImportError:
    _OCR_AVAILABLE = False
    log.warning("pytesseract non disponible — détection de salle par coordonnées désactivée")


class WindowManager:
    def __init__(self, title_contains: str):
        self.title_contains = title_contains.lower()
        self.hwnd = None

    def find(self) -> int:
        found = []

        def _cb(hwnd, _):
            if win32gui.IsWindowVisible(hwnd):
                title = win32gui.GetWindowText(hwnd).lower()
                if self.title_contains in title:
                    found.append(hwnd)

        win32gui.EnumWindows(_cb, None)
        if not found:
            raise RuntimeError(
                f"Fenêtre '{self.title_contains}' introuvable. "
                "Assurez-vous que Dofus est ouvert."
            )
        self.hwnd = found[0]
        log.info(f"Fenêtre Dofus trouvée: hwnd={self.hwnd}")
        return self.hwnd

    def focus_and_resize(self, width: int = 1920, height: int = 1080):
        """Met la fenêtre Dofus au premier plan sans la redimensionner."""
        if not self.hwnd:
            self.find()
        win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(self.hwnd)
        time.sleep(0.3)
        log.info("Fenêtre Dofus mise au premier plan")

    def focus(self):
        """Alias : met la fenêtre Dofus au premier plan."""
        if not self.hwnd:
            self.find()
        win32gui.ShowWindow(self.hwnd, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(self.hwnd)
        time.sleep(0.3)

    def get_rect(self):
        if not self.hwnd:
            self.find()
        return win32gui.GetWindowRect(self.hwnd)

    def is_foreground(self) -> bool:
        return win32gui.GetForegroundWindow() == self.hwnd


class ScreenCapture:
    def grab_cv2(self) -> np.ndarray:
        img = ImageGrab.grab()
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)

    def grab_region_cv2(self, x1: int, y1: int, x2: int, y2: int) -> np.ndarray:
        img = ImageGrab.grab(bbox=(x1, y1, x2, y2))
        return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


class TemplateMatcher:
    def find(
        self,
        screen: np.ndarray,
        template_path: str,
        threshold: float = 0.80,
    ):
        """Retourne (cx, cy) si le template est trouvé, sinon None."""
        tpl = cv2.imread(str(template_path))
        if tpl is None:
            log.warning(f"Template introuvable: {template_path}")
            return None
        result = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if max_val >= threshold:
            h, w = tpl.shape[:2]
            return (max_loc[0] + w // 2, max_loc[1] + h // 2)
        return None

    def find_best_from_sequences(
        self,
        screen: np.ndarray,
        sequences: dict,
        threshold: float = 0.70,
    ):
        """Trouve la salle courante parmi les séquences enregistrées.

        Chaque séquence peut contenir une 'crop_region' indiquant quelle
        zone de l'écran comparer — ce qui ignore les monstres/joueurs/effets
        qui varient à chaque combat.

        Retourne (room_name, score) ou None.
        """
        best_name, best_val = None, 0.0

        for room_name, seq in sequences.items():
            tpl_path = seq.get("template")
            if not tpl_path or not Path(tpl_path).exists():
                continue

            tpl = cv2.imread(str(tpl_path))
            if tpl is None:
                continue

            crop = seq.get("crop_region")
            if crop:
                # Comparer uniquement dans la région statique enregistrée
                x1, y1 = crop["x1"], crop["y1"]
                x2, y2 = crop["x2"], crop["y2"]
                roi = screen[y1:y2, x1:x2]
                # Le template est déjà la zone croppée → correspondance directe
                # On redimensionne le roi pour correspondre si nécessaire
                th, tw = tpl.shape[:2]
                rh, rw = roi.shape[:2]
                if rh < th or rw < tw:
                    log.warning(
                        f"ROI trop petit pour '{room_name}' — "
                        f"ROI=({rw}x{rh}) template=({tw}x{th}) "
                        f"crop=({x1},{y1})→({x2},{y2}) écran=({screen.shape[1]}x{screen.shape[0]}) "
                        f"— recapturer l'étape 2 de cette salle"
                    )
                    continue
                result = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
            else:
                # Pas de region enregistrée : cherche sur tout l'écran (moins fiable)
                log.debug(f"'{room_name}' sans crop_region — matching plein écran")
                result = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)

            _, max_val, _, _ = cv2.minMaxLoc(result)
            log.debug(f"  {room_name}: score={max_val:.3f}")
            if max_val > best_val:
                best_val = max_val
                best_name = room_name

        if best_val >= threshold:
            log.debug(f"Salle détectée : '{best_name}' (score={best_val:.3f})")
            return best_name, best_val
        log.debug(f"Aucune salle reconnue (meilleur score={best_val:.3f} < {threshold})")
        return None

    def detect_monsters_in_initiative(
        self,
        screen: np.ndarray,
        region: list,
        hsv_low: list,
        hsv_high: list,
        min_height: int = 30,
        max_height: int = 80,
    ) -> list:
        """Détecte les entrées 'monstre' dans la liste d'initiative par leur
        bordure colorée (rouge/orange).
        Retourne une liste de centres (cx, cy) en coordonnées écran absolues.
        """
        x1, y1, x2, y2 = region
        roi = screen[y1:y2, x1:x2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        low = np.array(hsv_low, dtype=np.uint8)
        high = np.array(hsv_high, dtype=np.uint8)
        mask = cv2.inRange(hsv, low, high)

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        centers = []
        for cnt in contours:
            bx, by, bw, bh = cv2.boundingRect(cnt)
            if min_height <= bh <= max_height and bw > 20:
                cx = x1 + bx + bw // 2
                cy = y1 + by + bh // 2
                centers.append((cx, cy))

        centers.sort(key=lambda p: p[1])
        return centers


class CoordinateReader:
    """Lit les coordonnées de carte affichées en haut à gauche de l'écran Dofus.

    En Dofus Retro, le coin top-left affiche toujours :
        Nom de la carte
        Coordonnées : X, Y

    Ces coordonnées sont uniques par salle → identification fiable sans être
    perturbée par les monstres, joueurs ou effets de combat.
    """

    # Zone où apparaît le texte des coordonnées (top-left de l'écran 1920x1080)
    # Ajustable via settings.json → combat.coord_region
    DEFAULT_REGION = (0, 0, 400, 90)

    # Regex pour extraire "X, Y" du texte OCR
    COORD_RE = re.compile(r"Coordonn[eé]es\s*[:\.]?\s*(-?\d+)\s*[,;]\s*(-?\d+)", re.IGNORECASE)

    def __init__(self, region: tuple = None):
        self.region = region or self.DEFAULT_REGION

    def read(self, screen: np.ndarray = None) -> tuple | None:
        """Retourne (x, y) des coordonnées de carte ou None si illisibles."""
        if not _OCR_AVAILABLE:
            return None

        if screen is None:
            from PIL import ImageGrab
            img = ImageGrab.grab(bbox=self.region)
        else:
            x1, y1, x2, y2 = self.region
            roi_bgr = screen[y1:y2, x1:x2]
            from PIL import Image
            img = Image.fromarray(cv2.cvtColor(roi_bgr, cv2.COLOR_BGR2RGB))

        # Préprocessing : agrandir + binariser pour meilleure OCR
        img_big = img.resize((img.width * 3, img.height * 3))
        arr = np.array(img_big.convert("L"))
        _, binarized = cv2.threshold(arr, 180, 255, cv2.THRESH_BINARY)
        from PIL import Image
        img_proc = Image.fromarray(binarized)

        text = pytesseract.image_to_string(
            img_proc,
            config="--psm 6 -c tessedit_char_whitelist=CoordnnéesaàâäèêëîïôùûüÂÊÎÔÛ0123456789,-: ",
        )
        log.debug(f"CoordinateReader OCR: {text!r}")

        m = self.COORD_RE.search(text)
        if m:
            coords = (int(m.group(1)), int(m.group(2)))
            log.debug(f"Coordonnées détectées : {coords}")
            return coords
        return None

    def read_as_key(self, screen: np.ndarray = None) -> str | None:
        """Retourne 'X,Y' comme clé de salle (ex: '2,-34'), ou None."""
        coords = self.read(screen)
        if coords:
            return f"{coords[0]},{coords[1]}"
        return None


class SpriteDetector:
    """Localise un sprite de monstre sur la carte (hors combat) par template matching.
    Utilisé pour trouver le monstre à cliquer-droit pour lancer le combat.
    """

    def find_sprite(
        self,
        screen: np.ndarray,
        sprite_path: str,
        threshold: float = 0.75,
        search_region: list = None,
    ) -> tuple | None:
        """Cherche le sprite dans la région donnée (ou tout l'écran).
        Retourne (cx, cy) du centre du sprite trouvé, ou None.
        """
        tpl = cv2.imread(str(sprite_path))
        if tpl is None:
            log.warning(f"Sprite template introuvable : {sprite_path}")
            return None

        if search_region:
            x1, y1, x2, y2 = search_region
            roi = screen[y1:y2, x1:x2]
            offset = (x1, y1)
        else:
            roi = screen
            offset = (0, 0)

        th, tw = tpl.shape[:2]
        rh, rw = roi.shape[:2]
        if rh < th or rw < tw:
            log.warning("Région de recherche plus petite que le sprite template")
            return None

        result = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)

        log.debug(f"SpriteDetector '{Path(sprite_path).name}': score={max_val:.3f} (seuil={threshold})")

        if max_val >= threshold:
            cx = offset[0] + max_loc[0] + tw // 2
            cy = offset[1] + max_loc[1] + th // 2
            log.info(f"Sprite '{Path(sprite_path).name}' trouvé à ({cx}, {cy}) score={max_val:.3f}")
            return (cx, cy)

        log.debug(f"Sprite '{Path(sprite_path).name}' non trouvé (score={max_val:.3f} < {threshold})")
        return None

    # Facteurs d'échelle pour la détection pré-combat (find_best_sprite) :
    # large plage ±25 % pour couvrir les monstres sur la carte monde.
    _SCALES_PRECOMBAT = (0.65, 0.75, 0.85, 0.925, 1.0, 1.075, 1.15, 1.25, 1.35)

    # Facteurs d'échelle pour la détection in-combat (find_all_sprites) :
    # plage réduite ±15 % — la grille de combat a des cases de taille quasi-fixe,
    # et 3 paliers au lieu de 5 = 3× plus rapide.
    _SCALES_COMBAT = (0.85, 1.0, 1.15)

    def find_all_sprites(
        self,
        screen: np.ndarray,
        sprite_paths: list,
        threshold: float = 0.50,
        search_region: list = None,
        min_distance: int = 40,
        exclude_templates: list = None,
        exclude_threshold: float = 0.55,
        scales: tuple = None,
        scales_per_path: dict = None,
        top_crop: float = 1.0,
    ) -> list[tuple[int, int]]:
        """Trouve TOUTES les instances de n'importe quel sprite de la liste.

        Matching multi-échelle en niveaux de gris + CLAHE + Canny edges.
        Chaque échelle est traitée indépendamment avec ses propres coordonnées
        exactes (pas de redimensionnement des cartes de scores).
        NMS par échelle puis NMS finale inter-sprites.
        Retourne [(cx, cy), ...] triés par score décroissant.
        """
        if scales is None:
            scales = self._SCALES_COMBAT

        if search_region:
            x1, y1, x2, y2 = search_region
            roi = screen[y1:y2, x1:x2]
            ox, oy = x1, y1
        else:
            roi = screen
            ox, oy = 0, 0

        # Trois représentations calculées une seule fois pour toute la ROI :
        # → gris        : sprites colorés/clairs
        # → CLAHE       : sprites sombres/noirs (égalisation adaptative locale)
        # → Canny edges : contours, invariant à la luminosité absolue
        _clahe    = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        gray_roi  = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        clahe_roi = _clahe.apply(gray_roi)
        edges_roi = cv2.Canny(clahe_roi, 40, 120)

        all_hits: list[tuple[int, int, float]] = []  # (cx, cy, score)

        for path in sprite_paths:
            if not Path(path).exists():
                log.debug(f"  sprite manquant : {path}")
                continue
            tpl_bgr = cv2.imread(str(path))
            if tpl_bgr is None:
                continue

            base_gray = cv2.cvtColor(tpl_bgr, cv2.COLOR_BGR2GRAY)

            # Recadrage vertical : on ne garde que les top_crop% supérieurs du sprite.
            # Les glyphes au sol et les cercles de sélection perturbent le bas —
            # la tête et le corps suffisent amplement à identifier le monstre.
            if top_crop < 1.0:
                keep_rows = max(4, int(round(base_gray.shape[0] * top_crop)))
                base_gray = base_gray[:keep_rows, :]
                log.debug(f"  '{Path(path).name}' top_crop={top_crop:.0%} → {keep_rows}px hauteur")

            orig_h, orig_w = base_gray.shape[:2]
            path_best = 0.0

            # Scales spécifiques à ce sprite si configurées, sinon scales globales
            path_scales = scales
            if scales_per_path:
                override = scales_per_path.get(path) or scales_per_path.get(str(path))
                if override:
                    path_scales = tuple(override)
                    log.debug(f"  '{Path(path).name}' scales override={path_scales}")

            for scale in path_scales:
                new_w = max(1, int(round(orig_w * scale)))
                new_h = max(1, int(round(orig_h * scale)))
                if gray_roi.shape[0] < new_h or gray_roi.shape[1] < new_w:
                    continue

                interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
                tpl_gray  = cv2.resize(base_gray, (new_w, new_h), interpolation=interp)
                tpl_clahe = _clahe.apply(tpl_gray)
                tpl_edges = cv2.Canny(tpl_clahe, 40, 120)

                res_gray  = cv2.matchTemplate(gray_roi,  tpl_gray,  cv2.TM_CCOEFF_NORMED)
                res_clahe = cv2.matchTemplate(clahe_roi, tpl_clahe, cv2.TM_CCOEFF_NORMED)
                res_edges = cv2.matchTemplate(edges_roi, tpl_edges, cv2.TM_CCOEFF_NORMED)
                res = np.maximum(np.maximum(res_gray, res_clahe), res_edges)

                scale_best = float(res.max()) if res.size > 0 else 0.0
                if scale_best > path_best:
                    path_best = scale_best
                log.debug(f"  '{Path(path).name}' scale={scale:.2f} best={scale_best:.3f}")

                # NMS indépendante par échelle — coordonnées exactes pour cette taille
                res_nms = res.copy()
                while True:
                    _, max_val, _, max_loc = cv2.minMaxLoc(res_nms)
                    if max_val < threshold:
                        break
                    # Centre dans l'espace écran avec la taille réelle du template à cette échelle
                    cx = ox + max_loc[0] + new_w // 2
                    cy = oy + max_loc[1] + new_h // 2
                    all_hits.append((cx, cy, max_val))
                    log.debug(f"  hit scale={scale:.2f}: ({cx},{cy}) score={max_val:.3f}")
                    sx1 = max(0, max_loc[0] - min_distance)
                    sy1 = max(0, max_loc[1] - min_distance)
                    sx2 = min(res_nms.shape[1], max_loc[0] + min_distance)
                    sy2 = min(res_nms.shape[0], max_loc[1] + min_distance)
                    res_nms[sy1:sy2, sx1:sx2] = 0.0

            log.debug(f"  '{Path(path).name}' meilleur score toutes échelles={path_best:.3f} seuil={threshold}")

        # NMS finale : supprimer les doublons entre sprites différents
        all_hits.sort(key=lambda h: -h[2])
        final: list[tuple[int, int]] = []
        for cx, cy, _ in all_hits:
            too_close = any(
                abs(cx - fx) < min_distance and abs(cy - fy) < min_distance
                for fx, fy in final
            )
            if not too_close:
                final.append((cx, cy))

        # Filtrage par sprites d'exclusion (faux positifs connus : cases sombres, décor…)
        if exclude_templates and final:
            filtered = []
            for cx, cy in final:
                is_fp = False
                for ex_path in exclude_templates:
                    if not Path(ex_path).exists():
                        continue
                    tpl_bgr = cv2.imread(str(ex_path))
                    if tpl_bgr is None:
                        continue
                    tpl_gray = cv2.cvtColor(tpl_bgr, cv2.COLOR_BGR2GRAY)
                    th, tw = tpl_gray.shape[:2]
                    # Extraire la région autour du hit (même taille que le template d'exclusion)
                    x1c = cx - ox - tw // 2
                    y1c = cy - oy - th // 2
                    x2c, y2c = x1c + tw, y1c + th
                    if x1c < 0 or y1c < 0 or x2c > roi.shape[1] or y2c > roi.shape[0]:
                        continue
                    patch = cv2.cvtColor(roi[y1c:y2c, x1c:x2c], cv2.COLOR_BGR2GRAY)
                    res_ex = cv2.matchTemplate(patch, tpl_gray, cv2.TM_CCOEFF_NORMED)
                    ex_score = float(res_ex.max())
                    log.debug(f"  exclusion '{Path(ex_path).name}' vs ({cx},{cy}) score={ex_score:.3f}")
                    if ex_score >= exclude_threshold:
                        log.info(f"  ({cx},{cy}) filtré par sprite d'exclusion '{Path(ex_path).name}' (score={ex_score:.3f})")
                        is_fp = True
                        break
                if not is_fp:
                    filtered.append((cx, cy))
            final = filtered

        log.info(f"find_all_sprites : {len(final)} instance(s) trouvée(s) → {final}")
        return final

    def find_best_sprite(
        self,
        screen: np.ndarray,
        sprite_paths: list,
        threshold: float = 0.75,
        search_region: list = None,
    ) -> tuple | None:
        """Essaie plusieurs sprites (ex: monstre arrière/avant-plan) et retourne
        la position du meilleur match au-dessus du seuil, ou None.
        """
        best_pos = None
        best_score = 0.0
        for path in sprite_paths:
            if not Path(path).exists():
                log.debug(f"Sprite manquant : {path}")
                continue
            pos = self._find_with_score(screen, path, search_region)
            if pos and pos[2] > best_score:
                best_score = pos[2]
                best_pos = (pos[0], pos[1])

        if best_score >= threshold:
            log.info(f"Meilleur sprite trouvé score={best_score:.3f} → {best_pos}")
            return best_pos

        log.debug(f"Aucun sprite trouvé (meilleur score={best_score:.3f} < {threshold})")
        return None

    def _find_with_score(
        self,
        screen: np.ndarray,
        sprite_path: str,
        search_region: list = None,
    ) -> tuple | None:
        """Retourne (cx, cy, score) ou None.
        Matching multi-échelle avec 3 représentations (gris, CLAHE, Canny)
        pour maximiser la détection pré-combat sur la carte.
        """
        tpl_bgr = cv2.imread(str(sprite_path))
        if tpl_bgr is None:
            return None
        if search_region:
            x1, y1, x2, y2 = search_region
            roi = screen[y1:y2, x1:x2]
            ox, oy = x1, y1
        else:
            roi = screen
            ox, oy = 0, 0

        base_gray = cv2.cvtColor(tpl_bgr, cv2.COLOR_BGR2GRAY)
        gray_roi  = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        orig_h, orig_w = base_gray.shape[:2]

        best_val  = 0.0
        best_loc  = (0, 0)
        for scale in self._SCALES_PRECOMBAT:
            new_w = max(1, int(round(orig_w * scale)))
            new_h = max(1, int(round(orig_h * scale)))
            if gray_roi.shape[0] < new_h or gray_roi.shape[1] < new_w:
                continue
            interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
            tpl = cv2.resize(base_gray, (new_w, new_h), interpolation=interp)
            result = cv2.matchTemplate(gray_roi, tpl, cv2.TM_CCOEFF_NORMED)
            _, val, _, loc = cv2.minMaxLoc(result)
            if val > best_val:
                best_val = val
                best_loc = loc

        log.debug(f"  _find_with_score '{Path(sprite_path).name}' best={best_val:.3f}")

        cx = ox + best_loc[0] + orig_w // 2
        cy = oy + best_loc[1] + orig_h // 2
        return (cx, cy, best_val)

    def wait_for_sprite(
        self,
        sprite_paths,
        threshold: float = 0.75,
        search_region: list = None,
        timeout: float = 10.0,
    ) -> tuple | None:
        """Attend qu'un sprite (ou liste de sprites) apparaisse. Retourne sa position ou None."""
        if isinstance(sprite_paths, str):
            sprite_paths = [sprite_paths]
        deadline = time.time() + timeout
        while time.time() < deadline:
            img = ImageGrab.grab()
            screen = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
            pos = self.find_best_sprite(screen, sprite_paths, threshold, search_region)
            if pos:
                return pos
            time.sleep(0.5)
        log.warning(f"Sprite(s) non trouvé(s) après {timeout}s")
        return None


class MonsterDetector:
    """Détecte les positions des monstres sur la grille de combat
    en cherchant leurs barres de vie (fins rectangles colorés au-dessus des sprites).

    En Dofus Retro, chaque entité affiche une barre de vie horizontale mince
    (verte/jaune/rouge) au-dessus de son sprite. On les détecte par forme + couleur.
    La région de la grille est configurable dans settings.json.
    """

    # Plages HSV pour les barres de vie (vert, jaune, rouge)
    HP_RANGES = [
        (np.array([35,  80, 80],  dtype=np.uint8), np.array([85,  255, 255], dtype=np.uint8)),  # vert
        (np.array([20,  80, 80],  dtype=np.uint8), np.array([35,  255, 255], dtype=np.uint8)),  # jaune
        (np.array([0,   120, 80], dtype=np.uint8), np.array([15,  255, 255], dtype=np.uint8)),  # rouge bas
        (np.array([165, 120, 80], dtype=np.uint8), np.array([180, 255, 255], dtype=np.uint8)),  # rouge haut
    ]

    def __init__(self):
        self._last_positions: list = []

    def find_on_grid(
        self,
        screen: np.ndarray,
        grid_region: list,
        min_bar_w: int = 20,
        max_bar_w: int = 90,
        min_bar_h: int = 3,
        max_bar_h: int = 14,
    ) -> list:
        """Retourne la liste des centres (cx, cy) des barres de vie détectées,
        triée par distance croissante depuis le centre de la grille.
        Les coordonnées sont absolues (écran entier).
        """
        x1, y1, x2, y2 = grid_region
        roi = screen[y1:y2, x1:x2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)

        # Masque combiné de toutes les plages de couleur de HP bar
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        for low, high in self.HP_RANGES:
            mask = cv2.bitwise_or(mask, cv2.inRange(hsv, low, high))

        # Fermeture morphologique pour boucher les trous dans les barres
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 2))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

        centers = []
        for cnt in contours:
            bx, by, bw, bh = cv2.boundingRect(cnt)
            # Filtrage par dimensions de barre de vie typique
            if not (min_bar_w <= bw <= max_bar_w and min_bar_h <= bh <= max_bar_h):
                continue
            # Ratio largeur/hauteur : une barre de vie est bien plus large que haute
            if bw / bh < 3:
                continue
            # Centre de la barre → centre du sprite est environ bh*4 en dessous
            cx = x1 + bx + bw // 2
            cy = y1 + by + bh // 2
            centers.append((cx, cy))

        # Trier par distance depuis le centre de la grille (monstres proches en premier)
        grid_cx = (x1 + x2) // 2
        grid_cy = (y1 + y2) // 2
        centers.sort(key=lambda p: (p[0] - grid_cx) ** 2 + (p[1] - grid_cy) ** 2)

        self._last_positions = centers
        log.debug(f"MonsterDetector: {len(centers)} barre(s) détectée(s) → {centers}")
        return centers

    @property
    def last_positions(self) -> list:
        return self._last_positions


# ── Détection par YOLO ───────────────────────────────────────────────────────

class YOLODetector:
    """Détecte les monstres via un modèle YOLOv8 entraîné.

    Interface compatible avec SpriteDetector.find_best_sprite() pour
    un remplacement transparent dans combat.py.
    """

    def __init__(self, model_path: str = "data/yolo/model/best.pt",
                 confidence: float = 0.5):
        self._model_path = model_path
        self._confidence = confidence
        self._model = None  # lazy-load

    def _load_model(self):
        if self._model is not None:
            return True
        if not Path(self._model_path).exists():
            log.warning(f"Modèle YOLO introuvable : {self._model_path}")
            return False
        try:
            from ultralytics import YOLO
            self._model = YOLO(self._model_path)
            log.info(f"Modèle YOLO chargé : {self._model_path}")
            return True
        except Exception as e:
            log.error(f"Erreur chargement YOLO : {e}")
            return False

    @property
    def is_available(self) -> bool:
        return self._load_model()

    def find_best_sprite(
        self,
        screen: np.ndarray,
        sprite_paths: list = None,
        threshold: float = None,
        search_region: list = None,
    ) -> tuple | None:
        """Détecte le monstre le plus confiant sur l'écran.

        Interface identique à SpriteDetector.find_best_sprite() :
          - sprite_paths : ignoré (YOLO détecte par classes, pas par templates)
          - threshold : confidence minimale (fallback sur self._confidence)
          - search_region : [x1, y1, x2, y2] pour limiter la zone de recherche
          - Retourne (cx, cy) du meilleur match ou None
        """
        if not self._load_model():
            return None

        conf = threshold if threshold is not None else self._confidence

        # Crop la région de recherche si spécifiée
        if search_region:
            x1, y1, x2, y2 = search_region
            roi = screen[y1:y2, x1:x2]
            ox, oy = x1, y1
        else:
            roi = screen
            ox, oy = 0, 0

        # Inférence YOLO
        results = self._model(roi, conf=conf, verbose=False)

        if not results or len(results[0].boxes) == 0:
            log.debug(f"YOLO: aucun monstre détecté (conf>={conf})")
            return None

        # Prendre la détection avec la meilleure confidence
        boxes = results[0].boxes
        best_idx = int(boxes.conf.argmax())
        best_conf = float(boxes.conf[best_idx])
        x1b, y1b, x2b, y2b = boxes.xyxy[best_idx].tolist()

        cx = int(ox + (x1b + x2b) / 2)
        cy = int(oy + (y1b + y2b) / 2)

        log.info(f"YOLO: monstre détecté à ({cx}, {cy}) conf={best_conf:.2f}")
        return (cx, cy)

    def find_all(
        self,
        screen: np.ndarray,
        threshold: float = None,
        search_region: list = None,
    ) -> list[tuple[int, int, float]]:
        """Détecte tous les monstres sur l'écran.
        Retourne [(cx, cy, confidence), ...] triés par confiance décroissante.
        """
        if not self._load_model():
            return []

        conf = threshold if threshold is not None else self._confidence

        if search_region:
            x1, y1, x2, y2 = search_region
            roi = screen[y1:y2, x1:x2]
            ox, oy = x1, y1
        else:
            roi = screen
            ox, oy = 0, 0

        results = self._model(roi, conf=conf, verbose=False)

        if not results or len(results[0].boxes) == 0:
            return []

        detections = []
        boxes = results[0].boxes
        for i in range(len(boxes)):
            c = float(boxes.conf[i])
            x1b, y1b, x2b, y2b = boxes.xyxy[i].tolist()
            cx = int(ox + (x1b + x2b) / 2)
            cy = int(oy + (y1b + y2b) / 2)
            detections.append((cx, cy, c))

        detections.sort(key=lambda d: d[2], reverse=True)
        log.info(f"YOLO: {len(detections)} monstre(s) détecté(s)")
        return detections
