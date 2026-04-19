"""
Recorder — configuration des salles du donjon Bouftou.

Onglet "Monstres" : bibliothèque globale de sprites (un sprite par type de monstre).
  → Chaque monstre peut avoir plusieurs variantes (arrière/avant-plan).

Chaque salle se configure en 5 étapes dans l'onglet "Configurer une salle" :
  Étape 1 — Nom de la salle
  Étape 2 — Screenshot de reconnaissance (décor statique, pas la grille)
  Étape 3 — Sélectionner le(s) monstre(s) déclencheur(s) depuis la bibliothèque
  Étape 4 — Placement de départ (cellule + bouton 'Prêt') + bouton 'Attaquer'
  Étape 5 — Séquence de combat (clics fixes + actions dynamiques)

Autres onglets :
  Navigation  — enregistrement des chemins de déplacement
  Calibration — templates UI (combat, mon tour, fin combat, loot)
  Salles      — voir / supprimer les salles configurées
"""

import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
import json
import os
import sys
import time
import datetime
import traceback
from pathlib import Path

from PIL import ImageGrab, ImageTk
from pynput import mouse as pmouse, keyboard as pkeyboard

# ── Répertoire de travail = dossier du script ────────────────────────────────
os.chdir(Path(__file__).parent)

# ── Dossiers (chemins absolus basés sur le script) ───────────────────────────
BASE_DIR       = Path(__file__).parent
DATA_DIR       = BASE_DIR / "data"
SEQUENCES_DIR  = DATA_DIR / "sequences"
NAV_DIR        = DATA_DIR / "nav_paths"
TEMPLATES_DIR  = DATA_DIR / "templates"
SPRITES_DIR    = TEMPLATES_DIR / "sprites"
UI_DIR         = TEMPLATES_DIR / "ui"
SETTINGS_PATH  = BASE_DIR / "config" / "settings.json"

for d in [SEQUENCES_DIR, NAV_DIR, SPRITES_DIR, UI_DIR]:
    d.mkdir(parents=True, exist_ok=True)


def load_cfg() -> dict:
    with open(SETTINGS_PATH, encoding="utf-8") as f:
        return json.load(f)


# ── Bibliothèque de monstres ─────────────────────────────────────────────────
# Structure sur disque :
#   data/templates/sprites/<nom_monstre>/<nom_monstre>_0.png
#                                       /<nom_monstre>_1.png  (variante)
#   ou à plat : data/templates/sprites/<nom_monstre>.png (variante unique)

_SCALE_PRESETS = {
    "Normal": (0.85, 1.0, 1.15),
    "Large":  (0.7, 0.85, 1.0, 1.15, 1.3),
    "XL":     (0.55, 0.7, 0.85, 1.0, 1.15, 1.3, 1.45),
}
_SCALE_PRESET_DEFAULT = "Normal"


def _monster_config_path(name: str) -> Path:
    return SPRITES_DIR / name / "config.json"


def _load_monster_config(name: str) -> dict:
    p = _monster_config_path(name)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_monster_config(name: str, cfg: dict):
    p = _monster_config_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_monster_library() -> list:
    """Retourne [{"name": str, "sprites": [...], "scale_preset": str, "scales": tuple}, ...] triés par nom."""
    result = []
    if not SPRITES_DIR.exists():
        return result
    seen_names = set()
    for monster_dir in sorted(SPRITES_DIR.iterdir()):
        if monster_dir.is_dir():
            sprites = sorted(str(p) for p in monster_dir.glob("*.png"))
            cfg = _load_monster_config(monster_dir.name)
            preset = cfg.get("scale_preset", _SCALE_PRESET_DEFAULT)
            scales = _SCALE_PRESETS.get(preset, _SCALE_PRESETS[_SCALE_PRESET_DEFAULT])
            result.append({"name": monster_dir.name, "sprites": sprites,
                           "scale_preset": preset, "scales": scales})
            seen_names.add(monster_dir.name)
    for png in sorted(SPRITES_DIR.glob("*.png")):
        stem = png.stem
        if stem not in seen_names:
            result.append({"name": stem, "sprites": [str(png)],
                           "scale_preset": _SCALE_PRESET_DEFAULT,
                           "scales": _SCALE_PRESETS[_SCALE_PRESET_DEFAULT]})
    return result


def _monster_dir(name: str) -> Path:
    d = SPRITES_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    return d

def save_cfg(cfg: dict):
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2, ensure_ascii=False)


# ── Enregistreur de clics global ────────────────────────────────────────────

class ClickRecorder:
    # Touches ignorées pendant l'enregistrement (alt-tab + hotkeys système)
    IGNORED_KEYS = {
        "alt", "alt_l", "alt_r", "alt_gr",
        "tab",
        "cmd", "cmd_l", "cmd_r", "win",
        "ctrl", "ctrl_l", "ctrl_r",
        "f9", "f10", "f11", "f12",  # hotkeys réservées pour le recorder
    }

    def __init__(self):
        self._actions: list = []
        self._mouse_listener = None
        self._kb_listener = None
        self._last_t: float = 0
        self.active: bool = False
        self.record_right_clicks: bool = True  # toujours actif
        self._held_keys: set = set()       # touches actuellement maintenues
        self._key_click_count: dict = {}   # nb de clics effectués pendant le maintien
        # Délai de grâce après start() pendant lequel les actions sont ignorées
        # (évite d'enregistrer le clic sur le bouton ⏺ du recorder)
        self._start_grace_until: float = 0.0

    def start(self, grace_ms: int = 300):
        self._actions, self._last_t, self.active = [], time.time(), True
        self._held_keys.clear()
        self._key_click_count.clear()
        self._start_grace_until = time.time() + grace_ms / 1000.0
        self._mouse_listener = pmouse.Listener(on_click=self._on_click)
        self._mouse_listener.start()
        self._kb_listener = pkeyboard.Listener(
            on_press=self._on_key_press,
            on_release=self._on_key_release,
        )
        self._kb_listener.start()

    def stop(self) -> list:
        self.active = False
        if self._mouse_listener:
            self._mouse_listener.stop()
            self._mouse_listener = None
        if self._kb_listener:
            self._kb_listener.stop()
            self._kb_listener = None
        self._held_keys.clear()
        self._key_click_count.clear()
        return list(self._actions)

    @staticmethod
    def _key_str(key) -> str | None:
        try:
            return key.char
        except AttributeError:
            return key.name

    def _is_ignored(self, key_str: str) -> bool:
        return key_str and key_str.lower() in self.IGNORED_KEYS

    def _on_key_press(self, key):
        if not self.active:
            return
        k = self._key_str(key)
        if not k or self._is_ignored(k):
            return
        self._held_keys.add(k)
        self._key_click_count[k] = 0

    def _on_key_release(self, key):
        if not self.active:
            return
        k = self._key_str(key)
        if not k or self._is_ignored(k):
            return
        if k in self._held_keys:
            self._held_keys.discard(k)
            # Aucun clic pendant le maintien → simple appui de touche
            if self._key_click_count.pop(k, 0) == 0:
                now = time.time()
                # Ne pas enregistrer pendant la période de grâce (post-start)
                if now >= self._start_grace_until:
                    self._actions.append({"type": "press_key", "key": k,
                                           "delay": round(now - self._last_t, 3)})
                    self._last_t = now

    def _on_click(self, x, y, button, pressed):
        if not pressed:
            return
        is_left  = button == pmouse.Button.left
        is_right = button == pmouse.Button.right and self.record_right_clicks
        if not is_left and not is_right:
            return

        now = time.time()
        # Ignorer les clics pendant la période de grâce (évite le clic sur ⏺)
        if now < self._start_grace_until:
            return

        delay = round(now - self._last_t, 3)
        self._last_t = now

        if self._held_keys:
            held = sorted(self._held_keys)[0]
            for k in self._held_keys:
                self._key_click_count[k] = self._key_click_count.get(k, 0) + 1
            if is_left:
                self._actions.append({"type": "hold_key_and_click",
                                       "key": held, "x": x, "y": y, "delay": delay})
            else:
                self._actions.append({"type": "hold_key_and_right_click",
                                       "key": held, "x": x, "y": y, "delay": delay})
        elif is_left:
            self._actions.append({"type": "click_absolute", "x": x, "y": y, "delay": delay})
        else:
            self._actions.append({"type": "right_click", "x": x, "y": y, "delay": delay})

    @property
    def actions(self) -> list:
        return list(self._actions)


# ── Sélecteur de zone (overlay plein écran) ─────────────────────────────────

class RegionSelector:
    """Affiche un screenshot en plein écran ; l'utilisateur dessine un rectangle.
    Retourne (x1, y1, x2, y2) en coordonnées écran, ou None si annulé.
    """
    def __init__(self, parent, screenshot):
        self.parent = parent
        self.screenshot = screenshot
        self.result = None
        self._start = None
        self._rect_id = None

    def run(self):
        win = tk.Toplevel(self.parent)
        win.attributes("-fullscreen", True)
        win.attributes("-topmost", True)
        win.configure(cursor="crosshair")
        self._win = win

        sw, sh = self.screenshot.size
        self._img = ImageTk.PhotoImage(self.screenshot)
        canvas = tk.Canvas(win, width=sw, height=sh, highlightthickness=0, cursor="crosshair")
        canvas.pack(fill=tk.BOTH, expand=True)
        canvas.create_image(0, 0, anchor=tk.NW, image=self._img)
        canvas.create_rectangle(0, 0, sw, 38, fill="black", stipple="gray50")
        canvas.create_text(sw // 2, 19,
                           text="Dessinez un rectangle (Echap = annuler)",
                           fill="white", font=("Segoe UI", 12, "bold"))
        self._canvas = canvas

        canvas.bind("<ButtonPress-1>",   self._press)
        canvas.bind("<B1-Motion>",       self._drag)
        canvas.bind("<ButtonRelease-1>", self._release)
        win.bind("<Escape>", lambda e: self._cancel())

        win.grab_set()
        self.parent.wait_window(win)
        return self.result

    def _press(self, e):
        self._start = (e.x, e.y)
        if self._rect_id:
            self._canvas.delete(self._rect_id)

    def _drag(self, e):
        if not self._start:
            return
        if self._rect_id:
            self._canvas.delete(self._rect_id)
        self._rect_id = self._canvas.create_rectangle(
            *self._start, e.x, e.y, outline="#00ff00", width=2)

    def _release(self, e):
        if not self._start:
            return
        x1, y1 = min(self._start[0], e.x), min(self._start[1], e.y)
        x2, y2 = max(self._start[0], e.x), max(self._start[1], e.y)
        if x2 - x1 < 10 or y2 - y1 < 10:
            messagebox.showwarning("Zone trop petite", "Dessinez une zone plus grande.",
                                   parent=self._win)
            return
        self.result = (x1, y1, x2, y2)
        self._win.destroy()

    def _cancel(self):
        self.result = None
        self._win.destroy()


class MultiBoxAnnotator:
    """Affiche un screenshot en plein écran ; l'utilisateur dessine plusieurs
    rectangles autour des monstres. Entrée = valider, Échap = annuler.
    Clic droit = supprimer le dernier rectangle.
    Retourne [(x1,y1,x2,y2), ...] ou None si annulé.
    """
    def __init__(self, parent, screenshot):
        self.parent = parent
        self.screenshot = screenshot
        self.boxes = []
        self.result = None
        self._start = None
        self._rect_id = None

    def run(self):
        win = tk.Toplevel(self.parent)
        win.attributes("-fullscreen", True)
        win.attributes("-topmost", True)
        win.configure(cursor="crosshair")
        self._win = win

        sw, sh = self.screenshot.size
        self._img = ImageTk.PhotoImage(self.screenshot)
        canvas = tk.Canvas(win, width=sw, height=sh, highlightthickness=0, cursor="crosshair")
        canvas.pack(fill=tk.BOTH, expand=True)
        canvas.create_image(0, 0, anchor=tk.NW, image=self._img)

        # Bandeau d'instructions
        canvas.create_rectangle(0, 0, sw, 42, fill="black", stipple="gray50")
        canvas.create_text(sw // 2, 21,
                           text="Dessinez des rectangles autour des monstres  |  "
                                "Clic droit = annuler dernier  |  Entrée = valider  |  Échap = annuler",
                           fill="white", font=("Segoe UI", 11, "bold"))
        self._canvas = canvas

        # Compteur
        self._count_text = canvas.create_text(
            sw - 20, 60, anchor=tk.E,
            text="0 monstre(s)", fill="#00ff00",
            font=("Segoe UI", 14, "bold"))

        canvas.bind("<ButtonPress-1>",   self._press)
        canvas.bind("<B1-Motion>",       self._drag)
        canvas.bind("<ButtonRelease-1>", self._release)
        canvas.bind("<ButtonPress-3>",   self._undo)
        win.bind("<Return>",  lambda e: self._confirm())
        win.bind("<Escape>",  lambda e: self._cancel())

        win.grab_set()
        self.parent.wait_window(win)
        return self.result

    def _press(self, e):
        self._start = (e.x, e.y)
        if self._rect_id:
            self._canvas.delete(self._rect_id)
            self._rect_id = None

    def _drag(self, e):
        if not self._start:
            return
        if self._rect_id:
            self._canvas.delete(self._rect_id)
        self._rect_id = self._canvas.create_rectangle(
            *self._start, e.x, e.y, outline="#00ff00", width=2, dash=(4, 2))

    def _release(self, e):
        if not self._start:
            return
        if self._rect_id:
            self._canvas.delete(self._rect_id)
            self._rect_id = None
        x1, y1 = min(self._start[0], e.x), min(self._start[1], e.y)
        x2, y2 = max(self._start[0], e.x), max(self._start[1], e.y)
        if x2 - x1 < 10 or y2 - y1 < 10:
            return  # trop petit, ignoré silencieusement
        # Dessiner le rectangle validé
        rect_id = self._canvas.create_rectangle(x1, y1, x2, y2,
                                                  outline="#00ff00", width=2)
        label_id = self._canvas.create_text(x1 + 3, y1 - 8,
                                              anchor=tk.W,
                                              text=f"#{len(self.boxes)+1}",
                                              fill="#00ff00",
                                              font=("Segoe UI", 10, "bold"))
        self.boxes.append((x1, y1, x2, y2, rect_id, label_id))
        self._update_count()
        self._start = None

    def _undo(self, e):
        if not self.boxes:
            return
        _, _, _, _, rect_id, label_id = self.boxes.pop()
        self._canvas.delete(rect_id)
        self._canvas.delete(label_id)
        self._update_count()

    def _update_count(self):
        self._canvas.itemconfig(self._count_text,
                                 text=f"{len(self.boxes)} monstre(s)")

    def _confirm(self):
        self.result = [(x1, y1, x2, y2) for x1, y1, x2, y2, _, _ in self.boxes]
        self._win.destroy()

    def _cancel(self):
        self.result = None
        self._win.destroy()


# ── Wizard de configuration d'une salle ─────────────────────────────────────

class RoomWizard(ttk.Frame):
    """Widget central de l'onglet 'Configurer une salle'.
    Affiche les 5 étapes dans un panneau scrollable avec indicateur de progression.
    """

    STEPS = [
        "① Nom",
        "② Reconnaissance",
        "③ Placement",
        "④ Séquence combat",
        "⑤ Farm",
    ]

    def __init__(self, parent, recorder: ClickRecorder, **kw):
        super().__init__(parent, **kw)
        self._rec = recorder
        self._data: dict = self._empty_room()
        self._extra_actions: list = []
        self._current_step = 0
        self._editing = False
        self._build()
        # Hotkey global F9 : toggle du recorder actif selon l'étape courante
        try:
            import keyboard as kb_lib
            kb_lib.add_hotkey("f9", self._hotkey_toggle_record)
        except Exception as e:
            print(f"[Warning] Hotkey F9 indisponible : {e}")

    def _hotkey_toggle_record(self):
        """Appelé quand F9 est pressée. Route vers le bon toggle selon l'étape.
        Utilise after() pour rester sur le thread Tk.
        """
        def _do():
            step = self._current_step
            if step == 3 and hasattr(self, "_rec_btn"):
                # Étape 4 (Séquence combat)
                self._toggle_record()
            elif step == 4 and self._data.get("room_type") == "farm" \
                    and hasattr(self, "_farm_move_rec_btn"):
                # Étape 5 (Farm : séquence de déplacement)
                self._farm_toggle_move_record()
        try:
            self.after(0, _do)
        except Exception:
            pass

    # ── Données ─────────────────────────────────────────────────────────────

    def _empty_room(self) -> dict:
        return {
            "room_name": "",
            "room_type": "combat",
            "template": None,
            "crop_region": None,
            "placement_cell": None,
            "actions": [],
            "fights_before_move": 1,
            "move_sequence": [],
            "set": "none",
        }

    def reset(self):
        self._data = self._empty_room()
        self._extra_actions = []
        self._rec.stop()
        self._editing = False
        self._goto(0)

    def load_room(self, data: dict):
        """Charge une salle existante dans le wizard pour l'éditer."""
        self._rec.stop()
        self._data = {
            "room_name":       data.get("room_name", ""),
            "room_type":       data.get("room_type", "combat"),
            "template":        data.get("template"),
            "crop_region":     data.get("crop_region"),
            "placement_cell":  data.get("placement_cell"),
            "actions":         [],
            "fights_before_move": data.get("fights_before_move", 1),
            "move_sequence":     list(data.get("move_sequence", [])),
            "set":               data.get("set", "none"),
        }
        self._extra_actions = list(data.get("actions", []))
        self._editing = True
        self._goto(0)

    # ── Construction UI ──────────────────────────────────────────────────────

    def _build(self):
        # Barre de progression
        prog = ttk.Frame(self)
        prog.pack(fill=tk.X, padx=8, pady=6)
        self._step_labels = []
        for i, label in enumerate(self.STEPS):
            lbl = ttk.Label(prog, text=label, font=("Segoe UI", 9),
                            relief=tk.GROOVE, padding=(6, 3))
            lbl.grid(row=0, column=i, padx=2)
            self._step_labels.append(lbl)

        ttk.Separator(self, orient=tk.HORIZONTAL).pack(fill=tk.X)

        # Zone de contenu (remplacée à chaque étape)
        self._content = ttk.Frame(self)
        self._content.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)

        # Bandeau mode édition
        self._edit_banner = ttk.Label(self, text="", foreground="#b05000",
                                       font=("Segoe UI", 9, "bold"))
        self._edit_banner.pack(anchor=tk.W, padx=10)

        # Boutons navigation
        nav = ttk.Frame(self)
        nav.pack(fill=tk.X, padx=8, pady=6)
        self._btn_back = ttk.Button(nav, text="◀ Précédent", command=self._prev)
        self._btn_back.pack(side=tk.LEFT)
        ttk.Button(nav, text="✚ Nouvelle salle", command=self._new_room).pack(side=tk.LEFT, padx=6)
        self._btn_next = ttk.Button(nav, text="Suivant ▶", command=self._next)
        self._btn_next.pack(side=tk.RIGHT)
        self._btn_save = ttk.Button(nav, text="💾 Sauvegarder la salle", command=self._save)
        self._btn_save.pack(side=tk.RIGHT, padx=6)

        self._goto(0)

    def _new_room(self):
        if messagebox.askyesno("Nouvelle salle",
                               "Abandonner les modifications et créer une nouvelle salle ?"):
            self.reset()

    def _goto(self, step: int):
        self._current_step = step
        self._rec.record_right_clicks = True
        # Bandeau édition
        if self._editing and self._data.get("room_name"):
            self._edit_banner.config(
                text=f"✏ Édition de la salle : « {self._data['room_name']} »"
            )
        else:
            self._edit_banner.config(text="")
        # Mettre à jour la barre
        for i, lbl in enumerate(self._step_labels):
            if i < step:
                lbl.configure(foreground="gray")
            elif i == step:
                lbl.configure(foreground="#1a6b1a", font=("Segoe UI", 9, "bold"))
            else:
                lbl.configure(foreground="black", font=("Segoe UI", 9))

        # Vider le contenu
        for w in self._content.winfo_children():
            w.destroy()

        builders = [
            self._build_step1,
            self._build_step2,
            self._build_step4,   # Placement (ex-step 4)
            self._build_step5,   # Séquence combat (ex-step 5)
            self._build_step6,   # Farm (ex-step 6)
        ]
        builders[step](self._content)

        max_step = 4 if self._data["room_type"] == "farm" else 3
        is_last = step >= max_step
        self._btn_back.config(state=tk.NORMAL if step > 0 else tk.DISABLED)
        self._btn_next.config(state=tk.NORMAL if not is_last else tk.DISABLED)
        self._btn_save.config(state=tk.NORMAL if is_last else tk.DISABLED)

    def _prev(self):
        if self._current_step > 0:
            self._goto(self._current_step - 1)

    def _next(self):
        if self._validate_current():
            self._goto(self._current_step + 1)

    def _validate_current(self) -> bool:
        step = self._current_step
        if step == 0 and not self._data["room_name"].strip():
            messagebox.showerror("Étape 1", "Entrez un nom de salle.")
            return False
        if step == 1 and not self._data["template"]:
            messagebox.showerror("Étape 2", "Capturez le screenshot de reconnaissance.")
            return False
        return True

    # ── Étape 1 : Nom ────────────────────────────────────────────────────────

    def _build_step1(self, parent):
        ttk.Label(parent, text="Nom de la salle :",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, pady=(10, 4))
        ttk.Label(parent, text="Ex : salle_1  salle_2  salle_boss",
                  foreground="gray").pack(anchor=tk.W)
        var = tk.StringVar(value=self._data["room_name"])
        entry = ttk.Entry(parent, textvariable=var, width=30, font=("Segoe UI", 11))
        entry.pack(anchor=tk.W, pady=6)
        entry.focus()

        def on_change(*_):
            self._data["room_name"] = var.get()
        var.trace_add("write", on_change)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Type de salle
        ttk.Label(parent, text="Type de salle :",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W)
        type_var = tk.StringVar(value=self._data["room_type"])

        combat_rb = ttk.Radiobutton(
            parent, text="Salle combat  — détection monstre → placement → séquence → auto-attaque",
            variable=type_var, value="combat")
        combat_rb.pack(anchor=tk.W, pady=2)

        click_rb = ttk.Radiobutton(
            parent, text="Salle click   — séquence de clics simple (gauche + droite), sans combat",
            variable=type_var, value="click")
        click_rb.pack(anchor=tk.W, pady=2)

        farm_rb = ttk.Radiobutton(
            parent, text="Salle farm    — N combats sur la map puis déplacement vers la suivante",
            variable=type_var, value="farm")
        farm_rb.pack(anchor=tk.W, pady=2)

        def on_type_change(*_):
            self._data["room_type"] = type_var.get()
            self._rec.record_right_clicks = (type_var.get() == "click")
        type_var.trace_add("write", on_type_change)

        # Afficher les salles déjà enregistrées
        existing = sorted(p.stem for p in SEQUENCES_DIR.glob("*.json"))
        if existing:
            ttk.Label(parent, text="Salles déjà configurées :",
                      foreground="gray", font=("Segoe UI", 8)).pack(anchor=tk.W, pady=(12, 2))
            ttk.Label(parent, text="  " + "  |  ".join(existing),
                      foreground="#555", font=("Segoe UI", 8)).pack(anchor=tk.W)

    # ── Étape 2 : Screenshot de reconnaissance ───────────────────────────────

    def _build_step2(self, parent):
        ttk.Label(
            parent,
            text="Screenshot de reconnaissance",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(10, 4))
        ttk.Label(
            parent,
            text=(
                "Prenez un screenshot du DÉCOR statique (murs, sol, porte).\n"
                "Évitez la grille — les monstres et joueurs y changent à chaque combat.\n"
                "Vous devrez dessiner un rectangle autour d'une zone fixe."
            ),
            wraplength=500, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=4)

        self._step2_status = tk.StringVar(
            value="✓ Capturé" if self._data["template"] else "Non capturé"
        )
        ttk.Label(parent, textvariable=self._step2_status,
                  font=("Segoe UI", 9, "bold"),
                  foreground="#1a6b1a" if self._data["template"] else "#cc0000"
                  ).pack(anchor=tk.W, pady=4)

        ttk.Button(parent, text="Capturer (1.5s de délai)",
                   command=self._capture_recognition).pack(anchor=tk.W)

    def _capture_recognition(self):
        name = self._data["room_name"].strip()
        if not name:
            messagebox.showerror("Étape 1 manquante", "Retournez à l'étape 1 et entrez un nom.")
            return
        self.winfo_toplevel().withdraw()
        time.sleep(1.5)
        full = ImageGrab.grab()
        self.winfo_toplevel().deiconify()

        sel = RegionSelector(self.winfo_toplevel(), full)
        region = sel.run()
        if region is None:
            return
        x1, y1, x2, y2 = region
        path = TEMPLATES_DIR / f"{name}.png"
        full.crop(region).save(path)
        self._data["template"] = str(path)
        self._data["crop_region"] = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
        self._step2_status.set(f"✓ Capturé — {path.name}  zone ({x1},{y1})→({x2},{y2})")

    # ── Étape 3 : Sélection des monstres depuis la bibliothèque ─────────────

    def _build_step3(self, parent):
        if self._data["room_type"] == "click":
            ttk.Label(parent, text="Non applicable — salle click",
                      foreground="gray", font=("Segoe UI", 10, "italic")).pack(pady=30)
            ttk.Label(parent,
                      text="Les salles click n'ont pas de monstre déclencheur.",
                      foreground="gray").pack()
            return
        ttk.Label(
            parent,
            text="Monstre(s) déclencheur(s) — bibliothèque",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(8, 2))
        ttk.Label(
            parent,
            text=(
                "Sélectionnez le(s) monstre(s) à clic-droiter pour lancer le combat.\n"
                "Chaque monstre peut avoir plusieurs variantes (arrière/avant-plan) —\n"
                "le bot essaiera toutes les variantes et utilisera le meilleur match.\n"
                "Gérez la bibliothèque dans l'onglet 'Monstres'."
            ),
            wraplength=520, justify=tk.LEFT, foreground="#444",
        ).pack(anchor=tk.W, pady=2)

        body = ttk.Frame(parent)
        body.pack(fill=tk.BOTH, expand=True, pady=4)

        # Bibliothèque (gauche)
        left = ttk.LabelFrame(body, text="Bibliothèque")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 4))
        self._lib_listbox = tk.Listbox(left, height=10, width=26, selectmode=tk.EXTENDED)
        self._lib_listbox.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        ttk.Button(left, text="→ Ajouter à la salle",
                   command=self._add_monster_to_room).pack(pady=2)

        # Sélection pour cette salle (droite)
        right = ttk.LabelFrame(body, text="Pour cette salle")
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._room_monsters_listbox = tk.Listbox(right, height=10, width=26)
        self._room_monsters_listbox.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        ttk.Button(right, text="← Retirer",
                   command=self._remove_monster_from_room).pack(pady=2)

        # Sprites à ignorer (faux positifs : cases sombres, décor…)
        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(10, 6))
        ttk.Label(
            parent,
            text="Sprites à ignorer (faux positifs)",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.W)
        ttk.Label(
            parent,
            text=(
                "Cases sombres ou éléments de décor confondus avec un monstre.\n"
                "Capturez la zone problématique — elle sera exclue de la détection."
            ),
            wraplength=520, justify=tk.LEFT, foreground="#444",
        ).pack(anchor=tk.W, pady=2)

        excl_row = ttk.Frame(parent)
        excl_row.pack(fill=tk.X, pady=2)
        self._excl_listbox = tk.Listbox(excl_row, height=4, width=30)
        self._excl_listbox.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))
        excl_btns = ttk.Frame(excl_row)
        excl_btns.pack(side=tk.LEFT)
        ttk.Button(excl_btns, text="📷 Capturer",
                   command=self._capture_exclude_sprite).pack(fill=tk.X, pady=2)
        ttk.Button(excl_btns, text="🗑 Supprimer",
                   command=self._remove_exclude_sprite).pack(fill=tk.X, pady=2)

        self._refresh_step3()

    def _refresh_step3(self):
        # Bibliothèque : grouper par nom de monstre
        self._lib_listbox.delete(0, tk.END)
        self._lib_entries = []  # liste de (monster_name, [sprite_paths])
        for m in _load_monster_library():
            label = f"{m['name']}  ({len(m['sprites'])} variant(s))"
            self._lib_listbox.insert(tk.END, label)
            self._lib_entries.append(m)

        # Salle : monstres déjà sélectionnés
        self._refresh_room_monsters_list()
        # Sprites exclus
        self._refresh_excl_list()

    def _refresh_room_monsters_list(self):
        self._room_monsters_listbox.delete(0, tk.END)
        for path in self._data["monster_sprites"]:
            self._room_monsters_listbox.insert(tk.END, Path(path).stem)

    def _refresh_excl_list(self):
        if not hasattr(self, "_excl_listbox"):
            return
        self._excl_listbox.delete(0, tk.END)
        for path in self._data.get("exclude_sprites", []):
            self._excl_listbox.insert(tk.END, Path(path).stem)

    def _capture_exclude_sprite(self):
        """Capture une zone de l'écran comme sprite d'exclusion."""
        room_name = self._data["room_name"].strip() or "room"
        excl_dir = TEMPLATES_DIR / "exclude"
        excl_dir.mkdir(parents=True, exist_ok=True)
        existing = list(excl_dir.glob(f"{room_name}_excl_*.png"))
        idx = len(existing)

        self.winfo_toplevel().withdraw()
        time.sleep(1.5)
        full = ImageGrab.grab()
        self.winfo_toplevel().deiconify()

        sel = RegionSelector(self.winfo_toplevel(), full)
        region = sel.run()
        if region is None:
            return
        path = excl_dir / f"{room_name}_excl_{idx}.png"
        full.crop(region).save(path)
        self._data.setdefault("exclude_sprites", []).append(str(path))
        self._refresh_excl_list()

    def _remove_exclude_sprite(self):
        sel = self._excl_listbox.curselection()
        if not sel:
            return
        excl = self._data.get("exclude_sprites", [])
        for idx in sorted(sel, reverse=True):
            if idx < len(excl):
                Path(excl[idx]).unlink(missing_ok=True)
                del excl[idx]
        self._refresh_excl_list()

    def _add_monster_to_room(self):
        sel = self._lib_listbox.curselection()
        if not sel:
            messagebox.showinfo("Info", "Sélectionnez un monstre dans la bibliothèque.")
            return
        for idx in sel:
            monster = self._lib_entries[idx]
            scales = list(monster.get("scales", _SCALE_PRESETS[_SCALE_PRESET_DEFAULT]))
            for sp in monster["sprites"]:
                if sp not in self._data["monster_sprites"]:
                    self._data["monster_sprites"].append(sp)
                # Mettre à jour les scales (au cas où elles ont changé dans la biblio)
                self._data.setdefault("sprite_scales", {})[sp] = scales
        self._refresh_room_monsters_list()

    def _remove_monster_from_room(self):
        sel = self._room_monsters_listbox.curselection()
        if not sel:
            return
        # Supprimer en ordre inverse pour ne pas décaler les indices
        for idx in sorted(sel, reverse=True):
            del self._data["monster_sprites"][idx]
        self._refresh_room_monsters_list()

    # ── Étape 4 : Placement ──────────────────────────────────────────────────

    def _build_step4(self, parent):
        if self._data["room_type"] == "click":
            ttk.Label(parent, text="Non applicable — salle click",
                      foreground="gray", font=("Segoe UI", 10, "italic")).pack(pady=30)
            ttk.Label(parent,
                      text="Les salles click n'ont pas de phase de placement.",
                      foreground="gray").pack()
            return

        ttk.Label(
            parent,
            text="Placement de départ",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor=tk.W, pady=(10, 4))
        ttk.Label(parent,
                  text=(
                      "Cellule sur laquelle se placer au début du combat.\n"
                      "Optionnel — si vide, le bot reste sur la position par défaut.\n"
                      "Les boutons 'Attaquer' et 'Prêt' se configurent dans l'onglet 'Calibration UI'."
                  ),
                  foreground="gray", wraplength=500).pack(anchor=tk.W, pady=(0, 8))

        self._cell_status = tk.StringVar(
            value=self._fmt_pos(self._data.get("placement_cell")) or "Non configuré (optionnel)"
        )
        ttk.Label(parent, textvariable=self._cell_status,
                  foreground="#1a6b1a").pack(anchor=tk.W, pady=2)
        ttk.Button(parent, text="Lire position curseur (3s)",
                   command=self._capture_cell).pack(anchor=tk.W)

        # ── Ensemble (double-clic avant combat) ─────────────────────────
        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=12)
        ttk.Label(parent, text="Ensemble à activer avant combat (optionnel)",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, pady=(4, 4))
        ttk.Label(parent,
                  text=(
                      "Double-clic sur la position de l'ensemble (configurée dans Calibration UI)\n"
                      "avant la détection du monstre. Utile pour switch entre ensemble Combat et PM."
                  ),
                  foreground="gray", wraplength=500).pack(anchor=tk.W, pady=(0, 6))

        set_var = tk.StringVar(value=self._data.get("set", "none"))
        for val, label in [("none", "Aucun"), ("combat", "Ensemble Combat"), ("pm", "Ensemble PM")]:
            ttk.Radiobutton(parent, text=label, variable=set_var, value=val).pack(anchor=tk.W, padx=8)

        def on_set_change(*_):
            self._data["set"] = set_var.get()
        set_var.trace_add("write", on_set_change)


    def _fmt_pos(self, pos_dict) -> str:
        if pos_dict and pos_dict.get("x"):
            return f"({pos_dict['x']}, {pos_dict['y']})"
        return ""

    def _capture_cell(self):
        self._after_3s(lambda x, y: (
            self._data.update({"placement_cell": {"x": x, "y": y}}),
            self._cell_status.set(f"({x}, {y})"),
        ))

    def _capture_attack_target(self):
        self._after_3s(lambda x, y: (
            self._data.update({"attack_target": {"x": x, "y": y}}),
            self._target_status.set(f"({x}, {y})"),
        ))

    def _after_3s(self, callback):
        import pyautogui
        self.winfo_toplevel().after(3000, lambda: callback(*pyautogui.position()))

    # ── Étape 5 : Séquence de combat ────────────────────────────────────────

    def _build_step5(self, parent):
        is_click_room = self._data["room_type"] == "click"
        ttk.Label(parent,
                  text="Séquence de clics" if is_click_room else "Séquence de combat",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, pady=(6, 2))
        if is_click_room:
            ttk.Label(
                parent,
                text=(
                    "Enregistrez vos clics gauche ET droite dans Dofus.\n"
                    "Le bot rejouera cette séquence exactement telle quelle."
                ),
                foreground="#444", wraplength=520, justify=tk.LEFT,
            ).pack(anchor=tk.W, pady=2)
        else:
            ttk.Label(
                parent,
                text=(
                    "Enregistrez vos clics DANS Dofus (sorts, déplacements).\n"
                    "Ajoutez des actions dynamiques avec les boutons ci-dessous.\n"
                    "Après la séquence, le bot passe automatiquement en auto-attaque."
                ),
                foreground="#444", wraplength=520, justify=tk.LEFT,
            ).pack(anchor=tk.W, pady=2)

        list_frame = ttk.Frame(parent)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=4)
        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL)
        self._seq_listbox = tk.Listbox(list_frame, height=8, width=70,
                                       selectmode=tk.EXTENDED,
                                       yscrollcommand=scrollbar.set,
                                       font=("Courier New", 8))
        scrollbar.config(command=self._seq_listbox.yview)
        self._seq_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.LEFT, fill=tk.Y)
        self._refresh_seq_display()

        # Boutons enregistrement
        ttk.Label(parent,
                  text="💡 Astuce : appuyez sur F9 dans Dofus pour démarrer/arrêter l'enregistrement.",
                  foreground="#0066cc", font=("Segoe UI", 9, "italic")).pack(anchor=tk.W, pady=(2, 4))
        rec_row = ttk.Frame(parent)
        rec_row.pack(anchor=tk.W, pady=2)
        self._rec_btn = ttk.Button(rec_row, text="⏺ Enregistrer clics (F9)",
                                   command=self._toggle_record)
        self._rec_btn.pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="▲ Monter",
                   command=self._seq_move_up).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="▼ Descendre",
                   command=self._seq_move_down).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="🗑 Supprimer sélection",
                   command=self._remove_selected).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="🗑 Tout effacer",
                   command=self._clear_seq).pack(side=tk.LEFT, padx=3)

        # Actions dynamiques
        dyn = ttk.LabelFrame(parent, text="Insérer une action dynamique")
        dyn.pack(fill=tk.X, pady=4)

        r1 = ttk.Frame(dyn)
        r1.pack(anchor=tk.W, padx=6, pady=3)
        ttk.Button(r1, text="⏳ Attendre son tour",
                   command=lambda: self._add({"type": "wait_my_turn", "delay": 0.0})
                   ).pack(side=tk.LEFT, padx=2)

    def _toggle_record(self):
        if not self._rec.active:
            self._rec.start()
            self._rec_btn.config(text="⏹ Arrêter (F9)")
            self._poll_record()
        else:
            self._rec.stop()
            self._extra_actions += self._rec.actions  # flush into extra
            self._rec_btn.config(text="⏺ Enregistrer clics (F9)")
            self._refresh_seq_display()

    def _poll_record(self):
        if self._rec.active:
            self._refresh_seq_display()
            self.after(200, self._poll_record)

    def _merged_actions(self) -> list:
        return list(self._extra_actions) + (self._rec.actions if self._rec.active else [])

    def _refresh_seq_display(self):
        actions = self._merged_actions()
        self._seq_listbox.delete(0, tk.END)
        for i, a in enumerate(actions):
            self._seq_listbox.insert(tk.END, f"{i+1:3d}. {self._fmt_action(a)}")
        self._seq_listbox.see(tk.END)

    @staticmethod
    def _fmt_action(a: dict) -> str:
        t = a.get("type", "click_absolute")
        if t == "click_absolute":
            return f"clic      ({a.get('x',0):4d}, {a.get('y',0):4d})  délai={a.get('delay',0):.2f}s"
        if t == "double_click":
            return f"dbl-clic  ({a.get('x',0):4d}, {a.get('y',0):4d})  délai={a.get('delay',0):.2f}s"
        if t == "right_click":
            return f"clic droit({a.get('x',0):4d}, {a.get('y',0):4d})  délai={a.get('delay',0):.2f}s"
        if t == "press_key":
            return f"touche    '{a.get('key','')}'              délai={a.get('delay',0):.2f}s"
        if t == "hold_key_and_click":
            return f"maintien  '{a.get('key','')}' + clic G ({a.get('x',0):4d}, {a.get('y',0):4d})  délai={a.get('delay',0):.2f}s"
        if t == "hold_key_and_right_click":
            return f"maintien  '{a.get('key','')}' + clic D ({a.get('x',0):4d}, {a.get('y',0):4d})  délai={a.get('delay',0):.2f}s"
        if t == "wait_my_turn":
            return "⏳ attendre mon tour"
        return f"{t} {a}"

    def _add(self, action: dict):
        self._extra_actions.append(action)
        self._refresh_seq_display()

    def _seq_move_up(self):
        sel = self._seq_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        actions = self._merged_actions()
        if idx == 0 or idx >= len(actions):
            return
        actions[idx - 1], actions[idx] = actions[idx], actions[idx - 1]
        self._extra_actions = actions
        if self._rec.active:
            self._rec._actions = []
        self._refresh_seq_display()
        self._seq_listbox.selection_set(idx - 1)

    def _seq_move_down(self):
        sel = self._seq_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        actions = self._merged_actions()
        if idx >= len(actions) - 1:
            return
        actions[idx], actions[idx + 1] = actions[idx + 1], actions[idx]
        self._extra_actions = actions
        if self._rec.active:
            self._rec._actions = []
        self._refresh_seq_display()
        self._seq_listbox.selection_set(idx + 1)

    def _remove_selected(self):
        sel = list(self._seq_listbox.curselection())
        if not sel:
            return
        actions = self._merged_actions()
        # Supprimer en ordre inverse pour ne pas décaler les indices
        for idx in sorted(sel, reverse=True):
            if idx < len(actions):
                del actions[idx]
        self._extra_actions = actions
        if self._rec.active:
            self._rec._actions = []
        self._refresh_seq_display()

    def _clear_seq(self):
        if messagebox.askyesno("Confirmer", "Effacer toute la séquence ?"):
            self._extra_actions = []
            if self._rec.active:
                self._rec._actions = []
            self._refresh_seq_display()

    # ── Étape 6 : Configuration Farm ───────────────────────────────────────

    def _build_step6(self, parent):
        if self._data["room_type"] != "farm":
            ttk.Label(parent, text="Non applicable — cette étape est réservée aux salles farm.",
                      foreground="gray", font=("Segoe UI", 10, "italic")).pack(pady=30)
            return

        ttk.Label(parent, text="Configuration Farm",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, pady=(10, 4))
        ttk.Label(parent,
                  text=(
                      "Nombre de combats à effectuer sur cette carte avant de\n"
                      "se déplacer vers la carte suivante."
                  ),
                  foreground="#444", wraplength=520).pack(anchor=tk.W, pady=(0, 8))

        # ── Nombre de combats ────────────────────────────────────────────────
        cfg_frame = ttk.Frame(parent)
        cfg_frame.pack(fill=tk.X, pady=4)

        ttk.Label(cfg_frame, text="Combats avant déplacement :").grid(row=0, column=0, sticky=tk.W, pady=3)
        self._farm_fights_var = tk.StringVar(value=str(self._data.get("fights_before_move", 1)))
        ttk.Spinbox(cfg_frame, textvariable=self._farm_fights_var,
                    from_=1, to=99, width=6).grid(row=0, column=1, sticky=tk.W, padx=6)

        def on_fights_change(*_):
            try:
                self._data["fights_before_move"] = int(self._farm_fights_var.get())
            except ValueError:
                pass
        self._farm_fights_var.trace_add("write", on_fights_change)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # ── Séquence de déplacement ──────────────────────────────────────────
        ttk.Label(parent, text="Séquence de déplacement (après les combats)",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, pady=(4, 2))
        ttk.Label(parent,
                  text=(
                      "Enregistrez les clics pour changer de carte après les N combats.\n"
                      "Ex : clic sur le bord de la carte pour passer à la map suivante."
                  ),
                  foreground="#444", wraplength=520).pack(anchor=tk.W, pady=(0, 4))

        list_frame = ttk.Frame(parent)
        list_frame.pack(fill=tk.BOTH, expand=True, pady=4)
        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL)
        self._farm_move_listbox = tk.Listbox(list_frame, height=6, width=70,
                                              selectmode=tk.EXTENDED,
                                              yscrollcommand=scrollbar.set,
                                              font=("Courier New", 8))
        scrollbar.config(command=self._farm_move_listbox.yview)
        self._farm_move_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.LEFT, fill=tk.Y)

        # Initialiser avec les actions existantes
        self._farm_move_extra = list(self._data.get("move_sequence", []))
        self._farm_move_rec = ClickRecorder()
        self._farm_refresh_move_list()

        ttk.Label(parent,
                  text="💡 Astuce : appuyez sur F9 dans Dofus pour démarrer/arrêter l'enregistrement.",
                  foreground="#0066cc", font=("Segoe UI", 9, "italic")).pack(anchor=tk.W, pady=(2, 4))
        rec_row = ttk.Frame(parent)
        rec_row.pack(anchor=tk.W, pady=2)
        self._farm_move_rec_btn = ttk.Button(rec_row, text="⏺ Enregistrer clics (F9)",
                                              command=self._farm_toggle_move_record)
        self._farm_move_rec_btn.pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="🗑 Supprimer sélection",
                   command=self._farm_remove_move_selected).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="🗑 Tout effacer",
                   command=self._farm_clear_move).pack(side=tk.LEFT, padx=3)

    def _farm_merged_move_actions(self) -> list:
        return list(self._farm_move_extra) + (
            self._farm_move_rec.actions if hasattr(self, '_farm_move_rec') and self._farm_move_rec.active else [])

    def _farm_refresh_move_list(self):
        actions = self._farm_merged_move_actions()
        self._farm_move_listbox.delete(0, tk.END)
        for i, a in enumerate(actions):
            self._farm_move_listbox.insert(tk.END, f"{i+1:3d}. {RoomWizard._fmt_action(a)}")
        self._farm_move_listbox.see(tk.END)

    def _farm_toggle_move_record(self):
        if not self._farm_move_rec.active:
            self._farm_move_rec.start()
            self._farm_move_rec_btn.config(text="⏹ Arrêter (F9)")
            self._farm_poll_move()
        else:
            self._farm_move_rec.stop()
            self._farm_move_extra += self._farm_move_rec.actions
            self._farm_move_rec_btn.config(text="⏺ Enregistrer clics (F9)")
            self._farm_refresh_move_list()

    def _farm_poll_move(self):
        if self._farm_move_rec.active:
            self._farm_refresh_move_list()
            self.after(200, self._farm_poll_move)

    def _farm_remove_move_selected(self):
        sel = list(self._farm_move_listbox.curselection())
        if not sel:
            return
        actions = self._farm_merged_move_actions()
        for idx in sorted(sel, reverse=True):
            if idx < len(actions):
                del actions[idx]
        self._farm_move_extra = actions
        if self._farm_move_rec.active:
            self._farm_move_rec._actions = []
        self._farm_refresh_move_list()

    def _farm_clear_move(self):
        if messagebox.askyesno("Confirmer", "Effacer toute la séquence de déplacement ?"):
            self._farm_move_extra = []
            if hasattr(self, '_farm_move_rec') and self._farm_move_rec.active:
                self._farm_move_rec._actions = []
            self._farm_refresh_move_list()

    # ── Sauvegarde ───────────────────────────────────────────────────────────

    def _save(self):
        if not self._validate_current():
            return
        name = self._data["room_name"].strip()
        actions = self._merged_actions()
        data = {
            "room_name": name,
            "room_type": self._data["room_type"],
            "template": self._data["template"],
            "crop_region": self._data["crop_region"],
            "placement_cell": self._data.get("placement_cell"),
            "set": self._data.get("set", "none"),
            "actions": actions,
            "created": datetime.datetime.now().isoformat(),
        }

        # Champs spécifiques au type farm
        if self._data["room_type"] == "farm":
            data["fights_before_move"] = self._data.get("fights_before_move", 1)
            data["move_sequence"] = (
                self._farm_merged_move_actions()
                if hasattr(self, '_farm_move_extra')
                else self._data.get("move_sequence", [])
            )
        path = SEQUENCES_DIR / f"{name}.json"
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        if self._data["room_type"] == "farm":
            n_fights = data.get("fights_before_move", 1)
            n_move = len(data.get("move_sequence", []))
            messagebox.showinfo("Sauvegardé",
                                f"Salle farm '{name}' sauvegardée :\n"
                                f"  {len(actions)} action(s) de combat\n"
                                f"  {n_fights} combat(s) avant déplacement\n"
                                f"  {n_move} action(s) de déplacement")
        else:
            messagebox.showinfo("Sauvegardé",
                                f"Salle '{name}' sauvegardée avec {len(actions)} actions.")
        self.reset()


# ── Application principale ───────────────────────────────────────────────────

class RecorderApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Dofus Bot — Enregistreur")
        self.root.geometry("620x720")
        self.root.resizable(False, True)
        self._rec = ClickRecorder()
        self._build()
        # Hotkey global F10 pour lancer/arrêter le bot
        try:
            import keyboard as kb_lib
            kb_lib.add_hotkey("f10", self._hotkey_bot_toggle)
            kb_lib.add_hotkey("f11", self._hotkey_bank_toggle)
        except Exception as e:
            print(f"[Warning] Hotkeys F10/F11 indisponibles : {e}")

    def _hotkey_bot_toggle(self):
        """Appelé quand F10 est pressée — démarre ou arrête le bot."""
        def _do():
            if not hasattr(self, "_bot_start_btn"):
                return
            # Si le bot tourne (bouton start désactivé), on stop
            if str(self._bot_start_btn["state"]) == "disabled":
                self._bot_stop()
            else:
                self._bot_start()
        try:
            self.root.after(0, _do)
        except Exception:
            pass

    def _hotkey_bank_toggle(self):
        """Appelé quand F11 est pressée — toggle l'enregistrement banque."""
        def _do():
            if hasattr(self, "_bank_rec_btn"):
                self._bank_toggle_record()
        try:
            self.root.after(0, _do)
        except Exception:
            pass

    def _build(self):
        self._nb = ttk.Notebook(self.root)
        self._nb.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        tabs = [
            ("▶ Bot",                self._build_bot_tab),
            ("Configurer une salle", self._build_room_tab),
            ("Calibration UI",       self._build_calib_tab),
            ("Salles enregistrées",  self._build_view_tab),
            ("Retour banque",        self._build_bank_tab),
            ("YOLO",                 self._build_yolo_tab),
            ("Debug",                self._build_debug_tab),
        ]
        for label, builder in tabs:
            frame = ttk.Frame(self._nb)
            self._nb.add(frame, text=label)
            builder(frame)

    # ── Onglet 0 : Bot ──────────────────────────────────────────────────────

    def _build_bot_tab(self, parent):
        import subprocess
        pad = {"padx": 8, "pady": 4}
        self._bot_proc   = None
        self._bot_dry    = tk.BooleanVar(value=False)

        # ── Status ──────────────────────────────────────────────────────────
        status_frame = ttk.Frame(parent)
        status_frame.pack(fill=tk.X, padx=8, pady=(10, 4))

        self._bot_status_sv = tk.StringVar(value="Arrêté")
        ttk.Label(status_frame, text="État :").pack(side=tk.LEFT)
        self._bot_status_lbl = ttk.Label(
            status_frame, textvariable=self._bot_status_sv,
            font=("Segoe UI", 11, "bold"), foreground="#cc0000"
        )
        self._bot_status_lbl.pack(side=tk.LEFT, padx=6)

        # ── Contrôles ───────────────────────────────────────────────────────
        ctrl_frame = ttk.Frame(parent)
        ctrl_frame.pack(anchor=tk.W, **pad)

        self._bot_start_btn = ttk.Button(
            ctrl_frame, text="▶ Démarrer (F10)", command=self._bot_start, width=16
        )
        self._bot_start_btn.pack(side=tk.LEFT, padx=3)

        self._bot_stop_btn = ttk.Button(
            ctrl_frame, text="⏹ Arrêter (F10)", command=self._bot_stop, width=16,
            state=tk.DISABLED
        )
        self._bot_stop_btn.pack(side=tk.LEFT, padx=3)

        ttk.Checkbutton(ctrl_frame, text="Dry-run (simulation, pas de clics)",
                        variable=self._bot_dry).pack(side=tk.LEFT, padx=12)

        ttk.Label(parent,
                  text="💡 Astuce : F10 pour démarrer/arrêter le bot depuis n'importe où.",
                  foreground="#0066cc", font=("Segoe UI", 9, "italic")).pack(anchor=tk.W, padx=8, pady=(4, 0))

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        # ── Log ─────────────────────────────────────────────────────────────
        ttk.Label(parent, text="Log du bot :",
                  font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, padx=8)

        log_frame = ttk.Frame(parent)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        sb = ttk.Scrollbar(log_frame, orient=tk.VERTICAL)
        self._bot_log = tk.Text(
            log_frame, state=tk.DISABLED,
            font=("Courier New", 8), bg="#1e1e1e", fg="#d4d4d4",
            yscrollcommand=sb.set, wrap=tk.WORD
        )
        sb.config(command=self._bot_log.yview)
        self._bot_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.LEFT, fill=tk.Y)

        ttk.Button(parent, text="Effacer log",
                   command=self._bot_clear_log).pack(anchor=tk.W, padx=8, pady=(0, 6))

    def _bot_log_write(self, msg: str):
        self._bot_log.config(state=tk.NORMAL)
        self._bot_log.insert(tk.END, msg)
        self._bot_log.see(tk.END)
        self._bot_log.config(state=tk.DISABLED)

    def _bot_clear_log(self):
        self._bot_log.config(state=tk.NORMAL)
        self._bot_log.delete("1.0", tk.END)
        self._bot_log.config(state=tk.DISABLED)

    def _bot_start(self):
        if self._bot_proc and self._bot_proc.poll() is None:
            return  # déjà en cours
        import subprocess, threading
        cmd = [sys.executable, "main.py"]
        if self._bot_dry.get():
            cmd.append("--dry")
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        self._bot_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            bufsize=1,
            cwd=str(Path(__file__).parent),
            env=env,
        )
        self._bot_status_sv.set("En cours…")
        self._bot_status_lbl.config(foreground="#1a6b1a")
        self._bot_start_btn.config(state=tk.DISABLED)
        self._bot_stop_btn.config(state=tk.NORMAL)
        self._bot_log_write(f"=== Bot démarré (PID {self._bot_proc.pid}) ===\n")

        threading.Thread(target=self._bot_read_output, daemon=True).start()
        self._bot_poll()

    def _bot_read_output(self):
        """Lit stdout du sous-processus et l'envoie dans le log (thread séparé)."""
        for line in self._bot_proc.stdout:
            self.root.after(0, self._bot_log_write, line)

    def _bot_poll(self):
        """Vérifie périodiquement si le processus s'est terminé."""
        if self._bot_proc and self._bot_proc.poll() is not None:
            code = self._bot_proc.returncode
            self._bot_log_write(f"=== Bot terminé (code {code}) ===\n")
            self._bot_status_sv.set("Arrêté")
            self._bot_status_lbl.config(foreground="#cc0000")
            self._bot_start_btn.config(state=tk.NORMAL)
            self._bot_stop_btn.config(state=tk.DISABLED)
        else:
            self.root.after(500, self._bot_poll)

    def _bot_stop(self):
        if self._bot_proc and self._bot_proc.poll() is None:
            self._bot_proc.terminate()
            self._bot_log_write("=== Arrêt demandé (SIGTERM) ===\n")

    # ── Onglet 1 : Bibliothèque de monstres ─────────────────────────────────

    def _build_monsters_tab(self, parent):
        pad = {"padx": 8, "pady": 4}

        ttk.Label(
            parent,
            text="Bibliothèque de monstres",
            font=("Segoe UI", 11, "bold"),
        ).pack(anchor=tk.W, **pad)
        ttk.Label(
            parent,
            text=(
                "Ajoutez ici chaque type de monstre du donjon.\n"
                "Chaque monstre peut avoir plusieurs variantes de sprite\n"
                "(ex: arrière-plan, avant-plan, orientation différente).\n"
                "Le bot essaiera toutes les variantes lors de la détection."
            ),
            wraplength=560, justify=tk.LEFT, foreground="#444",
        ).pack(anchor=tk.W, **pad)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=4)

        body = ttk.Frame(parent)
        body.pack(fill=tk.BOTH, expand=True, padx=8)

        # Liste des monstres (gauche)
        left = ttk.LabelFrame(body, text="Monstres enregistrés")
        left.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 6))

        self._monsters_listbox = tk.Listbox(left, height=14, width=28, exportselection=False)
        self._monsters_listbox.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        self._monsters_listbox.bind("<<ListboxSelect>>", self._on_monster_select)

        m_btn = ttk.Frame(left)
        m_btn.pack(pady=4)
        ttk.Button(m_btn, text="+ Nouveau monstre",
                   command=self._new_monster).pack(side=tk.LEFT, padx=3)
        ttk.Button(m_btn, text="🗑 Supprimer",
                   command=self._delete_monster).pack(side=tk.LEFT, padx=3)

        # Variantes du monstre sélectionné (droite)
        right = ttk.LabelFrame(body, text="Variantes du monstre sélectionné")
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._variants_listbox = tk.Listbox(right, height=14, width=28)
        self._variants_listbox.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        v_btn = ttk.Frame(right)
        v_btn.pack(pady=4)
        ttk.Button(v_btn, text="+ Ajouter variante",
                   command=self._add_variant).pack(side=tk.LEFT, padx=3)
        ttk.Button(v_btn, text="🗑 Supprimer",
                   command=self._delete_variant).pack(side=tk.LEFT, padx=3)

        # Plage d'échelle pour la détection de ce monstre
        scale_frame = ttk.LabelFrame(right, text="Plage de taille (détection)")
        scale_frame.pack(fill=tk.X, padx=4, pady=(6, 2))
        ttk.Label(scale_frame,
                  text="Normal ±15%  |  Large ±30%  |  XL ±45% (boss, grands monstres)",
                  foreground="#555", font=("Segoe UI", 8)).pack(anchor=tk.W, padx=4)
        self._scale_preset_var = tk.StringVar(value=_SCALE_PRESET_DEFAULT)
        preset_row = ttk.Frame(scale_frame)
        preset_row.pack(anchor=tk.W, padx=4, pady=2)
        for preset in _SCALE_PRESETS:
            ttk.Radiobutton(preset_row, text=preset,
                            variable=self._scale_preset_var, value=preset,
                            command=self._on_scale_preset_change).pack(side=tk.LEFT, padx=4)

        self._selected_monster: str | None = None
        self._refresh_monsters_tab()

    def _refresh_monsters_tab(self):
        self._monsters_listbox.delete(0, tk.END)
        self._lib = _load_monster_library()
        for m in self._lib:
            self._monsters_listbox.insert(
                tk.END, f"{m['name']}  ({len(m['sprites'])} variante(s))")
        self._variants_listbox.delete(0, tk.END)

    def _on_monster_select(self, _event=None):
        sel = self._monsters_listbox.curselection()
        if not sel:
            return
        monster = self._lib[sel[0]]
        self._selected_monster = monster["name"]
        self._variants_listbox.delete(0, tk.END)
        for sp in monster["sprites"]:
            self._variants_listbox.insert(tk.END, Path(sp).name)
        # Mettre à jour le sélecteur de plage
        self._scale_preset_var.set(monster.get("scale_preset", _SCALE_PRESET_DEFAULT))

    def _on_scale_preset_change(self):
        if not self._selected_monster:
            return
        preset = self._scale_preset_var.get()
        cfg = _load_monster_config(self._selected_monster)
        cfg["scale_preset"] = preset
        _save_monster_config(self._selected_monster, cfg)
        # Recharger la bibliothèque pour mettre à jour les scales en mémoire
        self._refresh_monsters_tab()
        # Re-sélectionner le même monstre
        for i, m in enumerate(self._lib):
            if m["name"] == self._selected_monster:
                self._monsters_listbox.selection_clear(0, tk.END)
                self._monsters_listbox.selection_set(i)
                self._monsters_listbox.see(i)
                self._on_monster_select()
                break

    def _new_monster(self):
        name = simpledialog.askstring(
            "Nouveau monstre",
            "Nom du monstre :\n(ex: bouftou_blanc, bouftou_royal)",
            parent=self.root,
        )
        if not name or not name.strip():
            return
        name = name.strip()
        try:
            _monster_dir(name)
            self._refresh_monsters_tab()
            # Sélectionner automatiquement le nouveau monstre
            for i, m in enumerate(self._lib):
                if m["name"] == name:
                    self._monsters_listbox.selection_clear(0, tk.END)
                    self._monsters_listbox.selection_set(i)
                    self._monsters_listbox.see(i)
                    self._on_monster_select()
                    break
        except Exception:
            messagebox.showerror("Erreur", traceback.format_exc())

    def _delete_monster(self):
        sel = self._monsters_listbox.curselection()
        if not sel:
            return
        monster = self._lib[sel[0]]
        name = monster["name"]
        if not messagebox.askyesno("Confirmer",
                                   f"Supprimer le monstre '{name}' et toutes ses variantes ?"):
            return
        import shutil
        monster_dir = SPRITES_DIR / name
        if monster_dir.is_dir():
            shutil.rmtree(monster_dir)
        # Fichier plat éventuel
        (SPRITES_DIR / f"{name}.png").unlink(missing_ok=True)
        self._selected_monster = None
        self._refresh_monsters_tab()

    def _add_variant(self):
        if not self._selected_monster:
            messagebox.showinfo("Info", "Sélectionnez d'abord un monstre dans la liste de gauche.")
            return
        try:
            monster_dir = _monster_dir(self._selected_monster)
            existing = list(monster_dir.glob("*.png"))
            idx = len(existing)

            self.root.withdraw()
            time.sleep(1.5)
            full = ImageGrab.grab()
            self.root.deiconify()

            sel = RegionSelector(self.root, full)
            region = sel.run()
            if region is None:
                return
            path = monster_dir / f"{self._selected_monster}_{idx}.png"
            full.crop(region).save(path)
            self._refresh_monsters_tab()
            # Re-sélectionner le même monstre
            for i, m in enumerate(self._lib):
                if m["name"] == self._selected_monster:
                    self._monsters_listbox.selection_clear(0, tk.END)
                    self._monsters_listbox.selection_set(i)
                    self._monsters_listbox.see(i)
                    self._on_monster_select()
                    break
            messagebox.showinfo("Ajouté", f"Variante {idx} ajoutée pour '{self._selected_monster}'.")
        except Exception:
            messagebox.showerror("Erreur", traceback.format_exc())

    def _delete_variant(self):
        sel = self._variants_listbox.curselection()
        if not sel or not self._selected_monster:
            return
        monster = next((m for m in self._lib if m["name"] == self._selected_monster), None)
        if not monster:
            return
        idx = sel[0]
        path = Path(monster["sprites"][idx])
        if messagebox.askyesno("Confirmer", f"Supprimer la variante '{path.name}' ?"):
            path.unlink(missing_ok=True)
            self._refresh_monsters_tab()

    # ── Onglet 1 : Wizard salle ──────────────────────────────────────────────

    def _build_room_tab(self, parent):
        self._wizard = RoomWizard(parent, self._rec)
        self._wizard.pack(fill=tk.BOTH, expand=True)

    # ── Onglet 2 : Calibration UI ────────────────────────────────────────────

    def _build_calib_tab(self, parent):
        pad = {"padx": 8, "pady": 4}
        ttk.Label(parent,
                  text="Capturez les éléments d'interface Dofus.",
                  wraplength=550).pack(**pad)
        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=4)

        # Templates UI
        templates_items = [
            ("placement_screen", "Élément visible pendant la PHASE DE PLACEMENT (grille, avant Prêt)"),
            ("in_combat",     "Élément visible EN COMBAT uniquement (timeline, après Prêt)"),
            ("my_turn",       "Ton portrait SEUL dans la timeline (sans l'encadré orange)"),
            ("loot_window",   "Fenêtre de loot (après le combat)"),
            ("attack_button", "Bouton 'Attaquer' du menu clic-droit monstre"),
            ("levelup",       "Popup de niveau (fenêtre montée de niveau)"),
            ("game_menu",     "Menu du jeu (affiché quand Échap est appuyé par erreur)"),
        ]
        for key, desc in templates_items:
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, **pad)
            tpl_path = UI_DIR / f"{key}.png"
            sv = tk.StringVar(value="✓" if tpl_path.exists() else "✗")
            ttk.Label(row, textvariable=sv, width=3).pack(side=tk.LEFT)
            ttk.Label(row, text=desc, width=46, anchor=tk.W).pack(side=tk.LEFT)
            ttk.Button(row, text="Capturer (1.5s)",
                       command=lambda k=key, s=sv: self._capture_ui(k, s)).pack(side=tk.LEFT)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Délai de fin de séquence click
        ttk.Label(parent, text="Délai de fin de séquence click (salles click) :",
                  font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, **pad)
        ttk.Label(parent,
                  text="Attente en secondes après la dernière action d'une séquence click.",
                  foreground="#444", wraplength=550).pack(anchor=tk.W, padx=8)
        delay_row = ttk.Frame(parent)
        delay_row.pack(fill=tk.X, padx=8, pady=3)
        cfg_delay = load_cfg()
        val_delay = cfg_delay.get("combat", {}).get("click_sequence_end_delay", 1.0)
        self._click_end_delay_var = tk.StringVar(value=str(val_delay))
        ttk.Label(delay_row, text="Délai (s) :", width=12, anchor=tk.W).pack(side=tk.LEFT)
        ttk.Spinbox(delay_row, textvariable=self._click_end_delay_var,
                    from_=0.0, to=10.0, increment=0.5, width=6,
                    format="%.1f").pack(side=tk.LEFT, padx=3)
        ttk.Button(delay_row, text="💾 Sauvegarder",
                   command=self._save_click_end_delay).pack(side=tk.LEFT, padx=6)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Raccourci clavier fin de tour
        ttk.Label(parent, text="Raccourci clavier :", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, **pad)
        row = ttk.Frame(parent)
        row.pack(fill=tk.X, padx=8, pady=3)
        cfg_end = load_cfg()
        val_end = cfg_end.get("combat", {}).get("end_turn_key", "")
        sv_end = tk.StringVar(value=str(val_end) if val_end else "Non configuré")
        ttk.Label(row, text="Passer son tour", width=35, anchor=tk.W).pack(side=tk.LEFT)
        ttk.Label(row, textvariable=sv_end, width=12, foreground="#1a6b1a").pack(side=tk.LEFT)
        ttk.Button(row, text="Enregistrer touche",
                   command=lambda s=sv_end: self._record_key("combat.end_turn_key", s)).pack(side=tk.LEFT, padx=3)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Zone de recherche des monstres (grid_region)
        ttk.Label(parent, text="Zone de recherche des monstres :", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, **pad)
        ttk.Label(parent,
                  text="Rectangle dans lequel le bot cherche les monstres (pré-combat et en combat).\n"
                       "Dessinez un rectangle qui couvre la zone de jeu sans le chat, la barre de sorts, etc.",
                  foreground="#444", wraplength=550).pack(anchor=tk.W, padx=8)

        grid_row = ttk.Frame(parent)
        grid_row.pack(fill=tk.X, padx=8, pady=3)
        cfg_gr = load_cfg()
        gr = cfg_gr.get("combat", {}).get("grid_region", [200, 100, 1700, 950])
        self._grid_region_sv = tk.StringVar(
            value=f"({gr[0]}, {gr[1]}) → ({gr[2]}, {gr[3]})" if gr else "Non configuré")
        ttk.Label(grid_row, textvariable=self._grid_region_sv,
                  foreground="#1a6b1a", width=30).pack(side=tk.LEFT)
        ttk.Button(grid_row, text="Dessiner la zone (1.5s)",
                   command=self._capture_grid_region).pack(side=tk.LEFT, padx=3)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Sorts fourbes
        ttk.Label(parent, text="Sorts fourbes (séquence automatique) :",
                  font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, **pad)
        fourbe_items = [
            ("combat.tremblement_pos",        "Tremblement"),
            ("combat.vent_empoisonne_pos",     "Vent Empoisonné"),
            ("combat.puissance_sylvestre_pos", "Puissance Sylvestre"),
        ]
        for key, desc in fourbe_items:
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, padx=8, pady=2)
            cfg = load_cfg()
            parts = key.split(".")
            val = cfg
            for p in parts:
                val = val.get(p, [0, 0])
            sv = tk.StringVar(value=f"({val[0]}, {val[1]})" if val[0] else "Non configuré")
            ttk.Label(row, text=desc, width=35, anchor=tk.W).pack(side=tk.LEFT)
            ttk.Label(row, textvariable=sv, width=16, foreground="#1a6b1a").pack(side=tk.LEFT)
            ttk.Button(row, text="Lire (3s)",
                       command=lambda k=key, s=sv: self._capture_pos(k, s)).pack(side=tk.LEFT)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Ensembles (double-clic avant détection monstre)
        ttk.Label(parent, text="Ensembles (double-clic avant combat) :",
                  font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, **pad)
        set_items = [
            ("combat.set_combat_pos", "Ensemble Combat"),
            ("combat.set_pm_pos",     "Ensemble PM"),
        ]
        for key, desc in set_items:
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, padx=8, pady=2)
            cfg = load_cfg()
            parts = key.split(".")
            val = cfg
            for p in parts:
                val = val.get(p, [0, 0])
            sv = tk.StringVar(value=f"({val[0]}, {val[1]})" if val[0] else "Non configuré")
            ttk.Label(row, text=desc, width=35, anchor=tk.W).pack(side=tk.LEFT)
            ttk.Label(row, textvariable=sv, width=16, foreground="#1a6b1a").pack(side=tk.LEFT)
            ttk.Button(row, text="Lire (3s)",
                       command=lambda k=key, s=sv: self._capture_pos(k, s)).pack(side=tk.LEFT)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # Positions boutons globaux
        pos_items = [
            ("combat.end_turn_button",       "Bouton 'Fin de tour'"),
            ("combat.ready_button",          "Bouton 'Prêt' (phase placement)"),
            ("loot.close_button",            "Bouton fermeture fenêtre loot"),
            ("levelup.close_button",         "Bouton fermeture popup niveau"),
            ("game_menu.cancel_button",      "Bouton 'Annuler' du menu jeu (Échap)"),
        ]
        ttk.Label(parent, text="Positions des boutons :", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, **pad)
        for key, desc in pos_items:
            row = ttk.Frame(parent)
            row.pack(fill=tk.X, padx=8, pady=2)
            cfg = load_cfg()
            parts = key.split(".")
            val = cfg
            for p in parts:
                val = val.get(p, [0, 0])
            sv = tk.StringVar(value=f"({val[0]}, {val[1]})" if val[0] else "Non configuré")
            ttk.Label(row, text=desc, width=35, anchor=tk.W).pack(side=tk.LEFT)
            ttk.Label(row, textvariable=sv, width=16, foreground="#1a6b1a").pack(side=tk.LEFT)
            ttk.Button(row, text="Lire (3s)",
                       command=lambda k=key, s=sv: self._capture_pos(k, s)).pack(side=tk.LEFT)

    def _capture_ui(self, key: str, sv: tk.StringVar):
        self.root.withdraw()
        time.sleep(1.5)
        full = ImageGrab.grab()
        self.root.deiconify()

        sel = RegionSelector(self.root, full)
        region = sel.run()
        if region is None:
            return

        path = UI_DIR / f"{key}.png"
        full.crop(region).save(path)
        sv.set("✓")
        messagebox.showinfo("Capturé", f"Template '{key}' sauvegardé ({path.name}).")

    def _capture_pos(self, cfg_key: str, sv: tk.StringVar):
        sv.set("Dans 3s...")
        self.root.after(3000, lambda: self._do_capture_pos(cfg_key, sv))

    def _record_key(self, cfg_key: str, sv: tk.StringVar):
        """Ouvre une petite fenêtre et attend que l'utilisateur appuie sur une touche."""
        import keyboard as kb_lib
        import threading

        win = tk.Toplevel(self.root)
        win.title("Enregistrer une touche")
        win.geometry("280x100")
        win.resizable(False, False)
        win.grab_set()
        win.attributes("-topmost", True)
        lbl = ttk.Label(win, text="Appuyez sur une touche...",
                        font=("Segoe UI", 11), anchor=tk.CENTER)
        lbl.pack(expand=True, fill=tk.BOTH, pady=20)

        cancelled = threading.Event()

        def listen():
            key_str = kb_lib.read_key(suppress=False)
            if cancelled.is_set():
                return
            cfg = load_cfg()
            parts = cfg_key.split(".")
            node = cfg
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            node[parts[-1]] = key_str
            save_cfg(cfg)
            self.root.after(0, lambda: sv.set(key_str))
            self.root.after(0, win.destroy)

        threading.Thread(target=listen, daemon=True).start()
        win.protocol("WM_DELETE_WINDOW", lambda: (cancelled.set(), win.destroy()))

    def _do_capture_pos(self, cfg_key: str, sv: tk.StringVar):
        import pyautogui
        x, y = pyautogui.position()
        cfg = load_cfg()
        parts = cfg_key.split(".")
        node = cfg
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = [x, y]
        save_cfg(cfg)
        sv.set(f"({x}, {y})")

    def _save_click_end_delay(self):
        try:
            val = float(self._click_end_delay_var.get())
        except ValueError:
            messagebox.showerror("Erreur", "Délai invalide (nombre décimal attendu).")
            return
        if val < 0:
            messagebox.showerror("Erreur", "Le délai doit être positif ou nul.")
            return
        cfg = load_cfg()
        cfg.setdefault("combat", {})["click_sequence_end_delay"] = val
        save_cfg(cfg)
        messagebox.showinfo("Sauvegardé", f"Délai fin de séquence click : {val}s")

    def _capture_grid_region(self):
        self.root.withdraw()
        time.sleep(1.5)
        full = ImageGrab.grab()
        self.root.deiconify()

        sel = RegionSelector(self.root, full)
        region = sel.run()
        if region is None:
            return

        x1, y1, x2, y2 = region
        cfg = load_cfg()
        cfg.setdefault("combat", {})["grid_region"] = [x1, y1, x2, y2]
        save_cfg(cfg)
        self._grid_region_sv.set(f"({x1}, {y1}) → ({x2}, {y2})")
        messagebox.showinfo("Sauvegardé",
                            f"Zone de recherche : ({x1}, {y1}) → ({x2}, {y2})")

    # ── Onglet 4 : Salles enregistrées ──────────────────────────────────────

    def _build_view_tab(self, parent):
        pad = {"padx": 8, "pady": 4}
        ttk.Label(parent, text="Salles enregistrées :", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, **pad)
        self._seq_list = tk.Listbox(parent, height=16, width=70, exportselection=False)
        self._seq_list.pack(**pad)
        self._seq_list.bind("<Double-Button-1>", lambda e: self._edit_selected())
        btn_row = ttk.Frame(parent)
        btn_row.pack(**pad)
        ttk.Button(btn_row, text="Rafraîchir",
                   command=self._refresh_view).grid(row=0, column=0, padx=4)
        ttk.Button(btn_row, text="✏ Éditer sélection",
                   command=self._edit_selected).grid(row=0, column=1, padx=4)
        ttk.Button(btn_row, text="Supprimer sélection",
                   command=self._delete_selected).grid(row=0, column=2, padx=4)
        self._refresh_view()

    def _refresh_view(self):
        self._seq_list.delete(0, tk.END)
        for p in sorted(SEQUENCES_DIR.glob("*.json")):
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            room_type = d.get("room_type", "combat")
            sprites = len(d.get("monster_sprites", []))
            actions = len(d.get("actions", []))
            info = ""
            if room_type == "farm":
                n_fights = d.get("fights_before_move", 1)
                n_move = len(d.get("move_sequence", []))
                info = f"{n_fights} combat(s)/map  {n_move} dépl.  "
            self._seq_list.insert(tk.END,
                f"{p.stem}  [{room_type}]  — {info}{actions} action(s)")

    def _selected_room_name(self) -> str | None:
        """Retourne le nom de la salle sélectionnée dans la liste, ou None."""
        sel = self._seq_list.curselection()
        if not sel:
            return None
        # Format : "nom_salle  [combat]  — 2 sprite(s)  5 action(s)"
        raw = self._seq_list.get(sel[0])
        return raw.split("[")[0].strip()

    def _edit_selected(self):
        name = self._selected_room_name()
        if not name:
            messagebox.showinfo("Info", "Sélectionnez une salle à éditer.")
            return
        path = SEQUENCES_DIR / f"{name}.json"
        if not path.exists():
            messagebox.showerror("Erreur", f"Fichier introuvable : {path}")
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        # Charger dans le wizard et basculer sur l'onglet "Configurer une salle"
        self._wizard.load_room(data)
        self._nb.select(1)  # index 1 = "Configurer une salle" (0=Bot)

    def _delete_selected(self):
        name = self._selected_room_name()
        if not name:
            return
        if messagebox.askyesno("Confirmer", f"Supprimer la salle '{name}' ?"):
            (SEQUENCES_DIR / f"{name}.json").unlink(missing_ok=True)
            (TEMPLATES_DIR / f"{name}.png").unlink(missing_ok=True)
            for f in SPRITES_DIR.glob(f"{name}_sprite_*.png"):
                f.unlink(missing_ok=True)
            self._refresh_view()

    # ── Onglet Debug ─────────────────────────────────────────────────────────

    # ── Onglet Retour banque ─────────────────────────────────────────────────

    def _build_bank_tab(self, parent):
        from bot.bank import BankManager, BANK_CFG_PATH
        pad = {"padx": 8, "pady": 4}

        self._bank_rec = ClickRecorder()
        self._bank_extra_actions: list = []

        # ── Config ──────────────────────────────────────────────────────────
        ttk.Label(parent, text="Configuration", font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)

        cfg_frame = ttk.Frame(parent)
        cfg_frame.pack(fill=tk.X, padx=8, pady=2)

        # Salle déclenchante (incrémente le compteur quand elle se termine)
        ttk.Label(cfg_frame, text="Salle déclenchante :").grid(row=0, column=0, sticky=tk.W, pady=3)
        self._bank_trigger_var = tk.StringVar()
        ttk.Entry(cfg_frame, textvariable=self._bank_trigger_var, width=25).grid(row=0, column=1, sticky=tk.W, padx=6)

        # Nombre de donjons
        ttk.Label(cfg_frame, text="Donjons avant banque :").grid(row=1, column=0, sticky=tk.W, pady=3)
        self._bank_count_var = tk.StringVar()
        ttk.Spinbox(cfg_frame, textvariable=self._bank_count_var,
                    from_=1, to=999, width=6).grid(row=1, column=1, sticky=tk.W, padx=6)

        # Compteur actuel
        ttk.Label(cfg_frame, text="Compteur actuel :").grid(row=2, column=0, sticky=tk.W, pady=3)
        self._bank_counter_sv = tk.StringVar(value="—")
        ttk.Label(cfg_frame, textvariable=self._bank_counter_sv,
                  foreground="#1a6b1a", font=("Segoe UI", 9, "bold")).grid(row=2, column=1, sticky=tk.W, padx=6)
        ttk.Button(cfg_frame, text="Remettre à zéro",
                   command=self._bank_reset_counter).grid(row=2, column=2, padx=6)

        self._bank_refresh_counter()

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        # ── Séquence ────────────────────────────────────────────────────────
        ttk.Label(parent, text="Séquence retour banque",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)
        ttk.Label(parent,
                  text=(
                      "Enregistrez tous les clics pour aller à la banque et en revenir.\n"
                      "Cette séquence est jouée automatiquement après N donjons."
                  ),
                  foreground="#444", wraplength=550).pack(anchor=tk.W, padx=8)

        list_frame = ttk.Frame(parent)
        list_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        sb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL)
        self._bank_listbox = tk.Listbox(list_frame, height=8, width=70,
                                        selectmode=tk.EXTENDED,
                                        yscrollcommand=sb.set,
                                        font=("Courier New", 8))
        sb.config(command=self._bank_listbox.yview)
        self._bank_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.LEFT, fill=tk.Y)
        self._bank_listbox.bind("<Double-Button-1>", lambda e: self._bank_edit_delay())

        ttk.Label(parent,
                  text="💡 Astuce : appuyez sur F11 dans Dofus pour démarrer/arrêter l'enregistrement.",
                  foreground="#0066cc", font=("Segoe UI", 9, "italic")).pack(anchor=tk.W, padx=8, pady=(2, 4))
        rec_row = ttk.Frame(parent)
        rec_row.pack(anchor=tk.W, padx=8, pady=2)
        self._bank_rec_btn = ttk.Button(rec_row, text="⏺ Enregistrer (F11)",
                                        command=self._bank_toggle_record)
        self._bank_rec_btn.pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="⏺ Dbl-clic",
                   command=self._bank_capture_double_click).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="▲ Monter",
                   command=self._bank_move_up).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="▼ Descendre",
                   command=self._bank_move_down).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="✏ Modifier délai",
                   command=self._bank_edit_delay).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="🗑 Supprimer sélection",
                   command=self._bank_remove_selected).pack(side=tk.LEFT, padx=3)
        ttk.Button(rec_row, text="🗑 Tout effacer",
                   command=self._bank_clear).pack(side=tk.LEFT, padx=3)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=8)

        ttk.Button(parent, text="💾 Sauvegarder",
                   command=self._bank_save).pack(anchor=tk.W, padx=8)

        # Charger config existante
        self._bank_load_existing()

    def _bank_load_existing(self):
        from bot.bank import BankManager
        bm  = BankManager()
        cfg = bm.load_cfg()
        self._bank_trigger_var.set(cfg.get("trigger_room", "salle_fin"))
        self._bank_count_var.set(str(cfg.get("dungeons_before_bank", 5)))
        self._bank_extra_actions = list(cfg.get("actions", []))
        self._bank_refresh_list()

    def _bank_refresh_counter(self):
        from bot.bank import BankManager
        bm  = BankManager()
        n   = bm.get_count()
        target = bm._get_target()
        self._bank_counter_sv.set(f"{n} / {target} donjons")

    def _bank_reset_counter(self):
        from bot.bank import BankManager
        BankManager().reset_count()
        self._bank_refresh_counter()

    def _bank_merged_actions(self) -> list:
        return list(self._bank_extra_actions) + (self._bank_rec.actions if self._bank_rec.active else [])

    def _bank_refresh_list(self):
        self._bank_listbox.delete(0, tk.END)
        for i, a in enumerate(self._bank_merged_actions()):
            self._bank_listbox.insert(tk.END, f"{i+1:3d}. {RoomWizard._fmt_action(a)}")
        self._bank_listbox.see(tk.END)

    def _bank_toggle_record(self):
        if not self._bank_rec.active:
            self._bank_rec.start()
            self._bank_rec_btn.config(text="⏹ Arrêter (F11)")
            self._bank_poll()
        else:
            self._bank_rec.stop()
            self._bank_extra_actions += self._bank_rec.actions
            self._bank_rec_btn.config(text="⏺ Enregistrer (F11)")
            self._bank_refresh_list()

    def _bank_capture_double_click(self):
        """Attend 3s puis capture la position de la souris et ajoute un double-clic."""
        import pyautogui as _pag
        self.root.after(3000, self._bank_do_capture_double_click)
        messagebox.showinfo(
            "Double-clic",
            "Positionnez la souris sur la cible.\nCapture dans 3 secondes…"
        )

    def _bank_do_capture_double_click(self):
        import pyautogui as _pag
        x, y = _pag.position()
        self._bank_extra_actions.append({
            "type":  "double_click",
            "x":     x,
            "y":     y,
            "delay": 0.5,
        })
        self._bank_refresh_list()

    def _bank_poll(self):
        if self._bank_rec.active:
            self._bank_refresh_list()
            self.root.after(200, self._bank_poll)

    def _bank_edit_delay(self):
        sel = self._bank_listbox.curselection()
        if not sel:
            messagebox.showinfo("Info", "Sélectionnez une action à modifier.")
            return
        idx = sel[0]
        actions = self._bank_merged_actions()
        if idx >= len(actions):
            return
        action = actions[idx]
        current = action.get("delay", 0.5)

        win = tk.Toplevel(self.root)
        win.title("Modifier le délai")
        win.geometry("280x120")
        win.resizable(False, False)
        win.grab_set()

        ttk.Label(win, text=f"Action : {RoomWizard._fmt_action(action)}",
                  wraplength=260, foreground="#444").pack(pady=(10, 4), padx=10)
        row = ttk.Frame(win)
        row.pack()
        ttk.Label(row, text="Délai (s) :").pack(side=tk.LEFT)
        var = tk.StringVar(value=str(current))
        entry = ttk.Entry(row, textvariable=var, width=8)
        entry.pack(side=tk.LEFT, padx=6)
        entry.select_range(0, tk.END)
        entry.focus()

        def ok():
            try:
                new_delay = float(var.get().replace(",", "."))
            except ValueError:
                messagebox.showerror("Erreur", "Valeur numérique requise.", parent=win)
                return
            actions[idx]["delay"] = round(new_delay, 3)
            self._bank_extra_actions = actions
            if self._bank_rec.active:
                self._bank_rec._actions = []
            self._bank_refresh_list()
            win.destroy()

        win.bind("<Return>", lambda _: ok())
        ttk.Button(win, text="OK", command=ok).pack(pady=8)

    def _bank_move_up(self):
        sel = self._bank_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        actions = self._bank_merged_actions()
        if idx == 0 or idx >= len(actions):
            return
        actions[idx - 1], actions[idx] = actions[idx], actions[idx - 1]
        self._bank_extra_actions = actions
        if self._bank_rec.active:
            self._bank_rec._actions = []
        self._bank_refresh_list()
        self._bank_listbox.selection_set(idx - 1)

    def _bank_move_down(self):
        sel = self._bank_listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        actions = self._bank_merged_actions()
        if idx >= len(actions) - 1:
            return
        actions[idx], actions[idx + 1] = actions[idx + 1], actions[idx]
        self._bank_extra_actions = actions
        if self._bank_rec.active:
            self._bank_rec._actions = []
        self._bank_refresh_list()
        self._bank_listbox.selection_set(idx + 1)

    def _bank_remove_selected(self):
        sel = list(self._bank_listbox.curselection())
        if not sel:
            return
        actions = self._bank_merged_actions()
        for idx in sorted(sel, reverse=True):
            if idx < len(actions):
                del actions[idx]
        self._bank_extra_actions = actions
        if self._bank_rec.active:
            self._bank_rec._actions = []
        self._bank_refresh_list()

    def _bank_clear(self):
        if messagebox.askyesno("Confirmer", "Effacer toute la séquence banque ?"):
            self._bank_extra_actions = []
            if self._bank_rec.active:
                self._bank_rec._actions = []
            self._bank_refresh_list()

    def _bank_save(self):
        from bot.bank import BankManager
        trigger = self._bank_trigger_var.get().strip()
        if not trigger:
            messagebox.showerror("Erreur", "Renseignez une salle déclenchante.")
            return
        try:
            n = int(self._bank_count_var.get())
        except ValueError:
            messagebox.showerror("Erreur", "Nombre de donjons invalide.")
            return
        cfg = {
            "trigger_room":         trigger,
            "dungeons_before_bank": n,
            "actions":              self._bank_merged_actions(),
        }
        BankManager().save_cfg(cfg)
        self._bank_refresh_counter()
        messagebox.showinfo("Sauvegardé",
                            f"Config banque sauvegardée — {len(cfg['actions'])} action(s), "
                            f"salle déclenchante : '{trigger}', tous les {n} donjons.")

    # ── Onglet YOLO ──────────────────────────────────────────────────────────

    def _build_yolo_tab(self, parent):
        pad = {"padx": 8, "pady": 4}

        # ── État du modèle ───────────────────────────────────────────────
        ttk.Label(parent, text="Détection YOLO",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)

        model_path = Path("data/yolo/model/best.pt")
        dataset_dir = Path("data/yolo/dataset/images")
        n_images = len(list(dataset_dir.glob("*.png"))) if dataset_dir.exists() else 0
        model_status = "✓ Modèle entraîné" if model_path.exists() else "✗ Pas encore entraîné"

        self._yolo_status_sv = tk.StringVar(value=f"{model_status}  |  {n_images} image(s) annotée(s)")
        ttk.Label(parent, textvariable=self._yolo_status_sv,
                  foreground="#1a6b1a" if model_path.exists() else "#b00",
                  font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, padx=8)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        # ── Annotation ───────────────────────────────────────────────────
        ttk.Label(parent, text="Annoter des screenshots",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)
        ttk.Label(parent,
                  text=(
                      "1. Capturez un screenshot du jeu (avec des monstres visibles)\n"
                      "2. Dessinez un rectangle autour de chaque monstre\n"
                      "3. Appuyez Entrée quand c'est fini, ou Échap pour annuler\n"
                      "Recommandé : 15-30 images sur des maps et monstres variés."
                  ),
                  foreground="#444", wraplength=550).pack(anchor=tk.W, padx=8)

        ann_row = ttk.Frame(parent)
        ann_row.pack(anchor=tk.W, **pad)
        ttk.Button(ann_row, text="📸 Capturer et annoter (1.5s)",
                   command=self._yolo_capture_annotate).pack(side=tk.LEFT, padx=3)
        ttk.Button(ann_row, text="🗑 Supprimer dernière image",
                   command=self._yolo_delete_last).pack(side=tk.LEFT, padx=3)

        # Liste des images annotées
        self._yolo_listbox = tk.Listbox(parent, height=6, width=70,
                                         font=("Courier New", 8))
        self._yolo_listbox.pack(padx=8, pady=4, fill=tk.X)
        self._yolo_refresh_list()

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        # ── Entraînement ─────────────────────────────────────────────────
        ttk.Label(parent, text="Entraînement",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)

        train_row = ttk.Frame(parent)
        train_row.pack(anchor=tk.W, **pad)
        self._yolo_train_btn = ttk.Button(train_row, text="🚀 Entraîner le modèle",
                                           command=self._yolo_train)
        self._yolo_train_btn.pack(side=tk.LEFT, padx=3)
        ttk.Button(train_row, text="🔍 Tester le modèle (1.5s)",
                   command=self._yolo_test).pack(side=tk.LEFT, padx=3)

        self._yolo_log = tk.Text(parent, height=8, width=70, state=tk.DISABLED,
                                  font=("Courier New", 8))
        self._yolo_log.pack(padx=8, pady=4, fill=tk.BOTH, expand=True)

    def _yolo_log_write(self, msg: str):
        self._yolo_log.config(state=tk.NORMAL)
        self._yolo_log.insert(tk.END, msg + "\n")
        self._yolo_log.see(tk.END)
        self._yolo_log.config(state=tk.DISABLED)

    def _yolo_refresh_list(self):
        self._yolo_listbox.delete(0, tk.END)
        dataset_dir = Path("data/yolo/dataset/images")
        labels_dir = Path("data/yolo/dataset/labels")
        if not dataset_dir.exists():
            return
        for img_path in sorted(dataset_dir.glob("*.png")):
            label_path = labels_dir / f"{img_path.stem}.txt"
            n_boxes = 0
            if label_path.exists():
                n_boxes = sum(1 for line in open(label_path) if line.strip())
            self._yolo_listbox.insert(tk.END,
                f"{img_path.name}  — {n_boxes} monstre(s) annoté(s)")

        n_images = self._yolo_listbox.size()
        model_exists = Path("data/yolo/model/best.pt").exists()
        model_status = "✓ Modèle entraîné" if model_exists else "✗ Pas encore entraîné"
        self._yolo_status_sv.set(f"{model_status}  |  {n_images} image(s) annotée(s)")

    def _yolo_capture_annotate(self):
        """Capture un screenshot puis ouvre l'annotateur multi-box."""
        self.root.withdraw()
        time.sleep(1.5)
        full = ImageGrab.grab()
        self.root.deiconify()

        annotator = MultiBoxAnnotator(self.root, full)
        boxes = annotator.run()

        if boxes is None or len(boxes) == 0:
            self._yolo_log_write("[Annotation] Annulé ou aucun rectangle dessiné")
            return

        # Sauvegarder l'image
        dataset_dir = Path("data/yolo/dataset/images")
        labels_dir = Path("data/yolo/dataset/labels")
        dataset_dir.mkdir(parents=True, exist_ok=True)
        labels_dir.mkdir(parents=True, exist_ok=True)

        existing = sorted(dataset_dir.glob("*.png"))
        idx = len(existing)
        img_name = f"capture_{idx:04d}"

        img_path = dataset_dir / f"{img_name}.png"
        full.save(img_path)

        # Sauvegarder les annotations en format YOLO
        img_w, img_h = full.size
        label_path = labels_dir / f"{img_name}.txt"
        with open(label_path, "w") as f:
            for (x1, y1, x2, y2) in boxes:
                # Format YOLO : class x_center y_center width height (normalisé 0-1)
                cx = ((x1 + x2) / 2) / img_w
                cy = ((y1 + y2) / 2) / img_h
                w = abs(x2 - x1) / img_w
                h = abs(y2 - y1) / img_h
                f.write(f"0 {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}\n")

        self._yolo_log_write(f"[Annotation] {img_name}.png — {len(boxes)} monstre(s) annotés")
        self._yolo_refresh_list()

    def _yolo_delete_last(self):
        dataset_dir = Path("data/yolo/dataset/images")
        labels_dir = Path("data/yolo/dataset/labels")
        images = sorted(dataset_dir.glob("*.png"))
        if not images:
            self._yolo_log_write("[Suppression] Aucune image à supprimer")
            return
        last = images[-1]
        last.unlink(missing_ok=True)
        (labels_dir / f"{last.stem}.txt").unlink(missing_ok=True)
        self._yolo_log_write(f"[Suppression] {last.name} supprimé")
        self._yolo_refresh_list()

    def _yolo_train(self):
        dataset_dir = Path("data/yolo/dataset/images")
        n_images = len(list(dataset_dir.glob("*.png"))) if dataset_dir.exists() else 0
        if n_images < 5:
            self._yolo_log_write(f"[Entraînement] Pas assez d'images ({n_images}/5 minimum)")
            return

        self._yolo_log_write(f"[Entraînement] Démarrage avec {n_images} images...")
        self._yolo_train_btn.config(state=tk.DISABLED, text="⏳ Entraînement en cours...")

        import threading

        def train_worker():
            try:
                from ultralytics import YOLO
                import json as _json

                cfg_path = Path("config/settings.json")
                with open(cfg_path, encoding="utf-8") as f:
                    cfg = _json.load(f)
                yolo_cfg = cfg.get("yolo", {})
                epochs = yolo_cfg.get("epochs", 50)
                imgsz  = yolo_cfg.get("imgsz", 640)

                # Générer data.yaml avec chemin absolu
                data_yaml = Path("data/yolo/data.yaml").resolve()
                dataset_abs = Path("data/yolo/dataset").resolve()
                with open(data_yaml, "w", encoding="utf-8") as yf:
                    yf.write(f"path: {dataset_abs}\n")
                    yf.write("train: images\n")
                    yf.write("val: images\n")
                    yf.write("names:\n")
                    yf.write("  0: monster\n")

                model = YOLO("yolov8n.pt")  # nano — rapide à entraîner
                results = model.train(
                    data=str(data_yaml),
                    epochs=epochs,
                    imgsz=imgsz,
                    batch=4,
                    project="data/yolo",
                    name="train",
                    exist_ok=True,
                    verbose=False,
                )

                # Copier le meilleur modèle (YOLO peut sauvegarder à différents endroits)
                candidates = [
                    Path("data/yolo/train/weights/best.pt"),
                    Path("runs/detect/data/yolo/train/weights/best.pt"),
                    Path("runs/detect/train/weights/best.pt"),
                ]
                best_src = None
                for c in candidates:
                    if c.exists():
                        best_src = c
                        break
                best_dst = Path("data/yolo/model/best.pt")
                best_dst.parent.mkdir(parents=True, exist_ok=True)
                if best_src:
                    import shutil
                    shutil.copy2(best_src, best_dst)
                    self.root.after(0, lambda: self._yolo_log_write(
                        f"[Entraînement] ✓ Terminé ! Modèle sauvegardé : {best_dst}"))
                else:
                    self.root.after(0, lambda: self._yolo_log_write(
                        "[Entraînement] ✗ best.pt non trouvé — vérifiez le dossier runs/"))

            except Exception as e:
                err_msg = str(e)
                self.root.after(0, lambda m=err_msg: self._yolo_log_write(
                    f"[Erreur entraînement] {m}"))

            self.root.after(0, lambda: (
                self._yolo_train_btn.config(state=tk.NORMAL, text="🚀 Entraîner le modèle"),
                self._yolo_refresh_list(),
            ))

        threading.Thread(target=train_worker, daemon=True).start()

    def _yolo_test(self):
        """Test visuel du modèle YOLO sur un screenshot."""
        self._yolo_log_write("[Test YOLO] Screenshot dans 1.5s...")
        self.root.after(1500, self._do_yolo_test)

    def _do_yolo_test(self):
        try:
            import cv2
            from bot.screen import ScreenCapture, YOLODetector
            import json as _json

            cfg_path = Path("config/settings.json")
            with open(cfg_path, encoding="utf-8") as f:
                cfg = _json.load(f)

            model_path = cfg.get("yolo", {}).get("model_path", "data/yolo/model/best.pt")
            confidence = cfg.get("yolo", {}).get("confidence", 0.5)
            search_region = cfg.get("combat", {}).get("grid_region")

            detector = YOLODetector(model_path, confidence)
            if not detector.is_available:
                self._yolo_log_write("[Test YOLO] ✗ Modèle non trouvé — entraînez d'abord")
                return

            capture = ScreenCapture()
            screen = capture.grab_cv2()
            annotated = screen.copy()

            detections = detector.find_all(screen, threshold=confidence,
                                            search_region=search_region)

            if search_region:
                x1r, y1r, x2r, y2r = search_region
                cv2.rectangle(annotated, (x1r, y1r), (x2r, y2r), (128, 128, 128), 1)

            for i, (cx, cy, conf) in enumerate(detections):
                # Dessiner un cercle + label
                color = (0, 255, 0) if conf >= confidence else (0, 165, 255)
                cv2.circle(annotated, (cx, cy), 25, color, 3)
                label = f"monstre {conf:.2f}"
                cv2.putText(annotated, label, (cx + 30, cy + 5),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)
                self._yolo_log_write(f"  #{i+1} ({cx}, {cy}) conf={conf:.2f}")

            if not detections:
                self._yolo_log_write("[Test YOLO] Aucun monstre détecté")

            out_path = Path("data") / "debug_yolo.png"
            cv2.imwrite(str(out_path), annotated)
            self._yolo_log_write(f"[Test YOLO] Image sauvegardée : {out_path}")

            import subprocess
            subprocess.Popen(["start", "", str(out_path.resolve())], shell=True)

        except Exception as e:
            import traceback as _tb
            self._yolo_log_write(f"[Erreur test YOLO] {e}")
            self._yolo_log_write(_tb.format_exc())

    # ── Onglet Debug ─────────────────────────────────────────────────────────

    def _build_debug_tab(self, parent):
        pad = {"padx": 8, "pady": 4}

        # ── Détection de salle ──────────────────────────────────────────────
        ttk.Label(parent, text="Test détection de salle",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)
        ttk.Label(parent,
                  text="Capture l'écran et cherche quelle salle correspond (template matching).",
                  foreground="#444").pack(anchor=tk.W, padx=8)

        det_row = ttk.Frame(parent)
        det_row.pack(anchor=tk.W, **pad)
        ttk.Button(det_row, text="Tester détection (1.5s)",
                   command=self._debug_detect_room).pack(side=tk.LEFT, padx=3)
        self._debug_detect_result = tk.StringVar(value="—")
        ttk.Label(det_row, textvariable=self._debug_detect_result,
                  font=("Segoe UI", 9, "bold"), foreground="#1a6b1a").pack(side=tk.LEFT, padx=8)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        # ── Test séquence ───────────────────────────────────────────────────
        ttk.Label(parent, text="Test séquence d'une salle",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)
        ttk.Label(parent,
                  text="Sélectionnez une salle et lancez sa séquence (3s de délai).",
                  foreground="#444").pack(anchor=tk.W, padx=8)

        sel_row = ttk.Frame(parent)
        sel_row.pack(anchor=tk.W, **pad)
        ttk.Label(sel_row, text="Salle :").pack(side=tk.LEFT)
        self._debug_room_var = tk.StringVar()
        self._debug_room_cb = ttk.Combobox(sel_row, textvariable=self._debug_room_var,
                                            width=28, state="readonly")
        self._debug_room_cb.pack(side=tk.LEFT, padx=6)
        ttk.Button(sel_row, text="Rafraîchir",
                   command=self._debug_refresh_rooms).pack(side=tk.LEFT, padx=3)

        run_row = ttk.Frame(parent)
        run_row.pack(anchor=tk.W, **pad)
        ttk.Button(run_row, text="▶ Lancer séquence (3s)",
                   command=self._debug_run_sequence).pack(side=tk.LEFT, padx=3)
        ttk.Button(run_row, text="▶ Lancer combat complet (3s)",
                   command=self._debug_run_full).pack(side=tk.LEFT, padx=3)
        self._debug_auto_stop_btn = ttk.Button(run_row, text="▶ Auto-combat (3s)",
                   command=self._debug_run_auto_combat)
        self._debug_auto_stop_btn.pack(side=tk.LEFT, padx=3)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        # ── Tests ponctuels ─────────────────────────────────────────────────
        ttk.Label(parent, text="Tests ponctuels (instantané)",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)

        spot_row = ttk.Frame(parent)
        spot_row.pack(anchor=tk.W, **pad)

        ttk.Button(spot_row, text="Détecter monstre (salle sélectionnée)",
                   command=self._debug_detect_monster).pack(side=tk.LEFT, padx=3)
        ttk.Button(spot_row, text="🔍 Debug sprites (visuel)",
                   command=self._debug_sprite_visual).pack(side=tk.LEFT, padx=3)
        ttk.Button(spot_row, text="Fin de combat ?",
                   command=self._debug_detect_combat_over).pack(side=tk.LEFT, padx=3)
        ttk.Button(spot_row, text="Mon tour ?",
                   command=self._debug_detect_my_turn).pack(side=tk.LEFT, padx=3)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        # ── Test séquence banque ─────────────────────────────────────────────
        ttk.Label(parent, text="Test trajet banque",
                  font=("Segoe UI", 10, "bold")).pack(anchor=tk.W, **pad)
        ttk.Label(parent,
                  text="Lance la séquence banque enregistrée (3s de délai). Ne remet PAS le compteur à zéro.",
                  foreground="#444").pack(anchor=tk.W, padx=8)

        bank_row = ttk.Frame(parent)
        bank_row.pack(anchor=tk.W, **pad)
        ttk.Button(bank_row, text="▶ Lancer trajet banque (3s)",
                   command=self._debug_run_bank).pack(side=tk.LEFT, padx=3)

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=6)

        # ── Log ─────────────────────────────────────────────────────────────
        ttk.Label(parent, text="Log :", font=("Segoe UI", 9, "bold")).pack(anchor=tk.W, padx=8)
        self._debug_log = tk.Text(parent, height=10, width=70, state=tk.DISABLED,
                                  font=("Courier New", 8))
        self._debug_log.pack(padx=8, pady=4)

        self._debug_refresh_rooms()

    def _debug_log_write(self, msg: str):
        self._debug_log.config(state=tk.NORMAL)
        self._debug_log.insert(tk.END, msg + "\n")
        self._debug_log.see(tk.END)
        self._debug_log.config(state=tk.DISABLED)

    def _debug_refresh_rooms(self):
        rooms = sorted(p.stem for p in SEQUENCES_DIR.glob("*.json"))
        self._debug_room_cb["values"] = rooms
        if rooms and not self._debug_room_var.get():
            self._debug_room_cb.current(0)

    def _debug_detect_room(self):
        self._debug_detect_result.set("Détection dans 1.5s...")
        self.root.after(1500, self._do_debug_detect)

    def _do_debug_detect(self):
        try:
            import cv2
            import json as _json
            from bot.screen import ScreenCapture, TemplateMatcher
            capture = ScreenCapture()
            matcher = TemplateMatcher()
            screen = capture.grab_cv2()

            sequences = {}
            for p in SEQUENCES_DIR.glob("*.json"):
                with open(p, encoding="utf-8") as f:
                    d = _json.load(f)
                sequences[d["room_name"]] = d

            if not sequences:
                self._debug_detect_result.set("Aucune salle configurée")
                return

            # Calculer tous les scores pour le log
            self._debug_log_write("[Détection] Scores par salle :")
            for room_name, seq in sequences.items():
                tpl_path = seq.get("template")
                if not tpl_path or not Path(tpl_path).exists():
                    self._debug_log_write(f"  {room_name}: template manquant")
                    continue
                tpl = cv2.imread(str(tpl_path))
                crop = seq.get("crop_region")
                if crop:
                    roi = screen[crop["y1"]:crop["y2"], crop["x1"]:crop["x2"]]
                else:
                    roi = screen
                if roi.shape[0] < tpl.shape[0] or roi.shape[1] < tpl.shape[1]:
                    self._debug_log_write(f"  {room_name}: ROI trop petit")
                    continue
                res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
                _, max_val, _, _ = cv2.minMaxLoc(res)
                self._debug_log_write(f"  {room_name}: {max_val:.3f}")

            result = matcher.find_best_from_sequences(screen, sequences, threshold=0.60)
            if result:
                name, score = result
                msg = f"✓ '{name}'  (score={score:.3f})"
                self._debug_detect_result.set(msg)
                self._debug_log_write(f"[Détection] → {msg}")
            else:
                self._debug_detect_result.set("✗ Aucune salle reconnue (seuil 0.70)")
                self._debug_log_write("[Détection] → aucune salle au-dessus du seuil 0.70")
        except Exception as e:
            self._debug_detect_result.set(f"Erreur : {e}")
            self._debug_log_write(f"[Erreur détection] {e}")

    def _debug_run_sequence(self):
        name = self._debug_room_var.get()
        if not name:
            messagebox.showinfo("Info", "Sélectionnez une salle.")
            return
        self._debug_log_write(f"[Séquence] '{name}' dans 3s...")
        self.root.after(3000, lambda: self._do_debug_sequence(name))

    def _do_debug_sequence(self, name: str):
        try:
            import json as _json
            from bot.combat import CombatManager
            path = SEQUENCES_DIR / f"{name}.json"
            with open(path, encoding="utf-8") as f:
                room = _json.load(f)
            cfg = load_cfg()
            combat = CombatManager(cfg)
            room_type = room.get("room_type", "combat")
            self._debug_log_write(f"[Séquence] Exécution ({room_type})...")
            if room_type == "click":
                combat.execute_click_sequence(room)
            else:
                combat.execute_sequence(room)
            self._debug_log_write("[Séquence] Terminée.")
        except Exception as e:
            self._debug_log_write(f"[Erreur séquence] {e}")

    def _debug_run_full(self):
        name = self._debug_room_var.get()
        if not name:
            messagebox.showinfo("Info", "Sélectionnez une salle.")
            return
        self._debug_log_write(f"[Combat complet] '{name}' dans 3s...")
        self.root.after(3000, lambda: self._do_debug_full(name))

    def _do_debug_full(self, name: str):
        try:
            import json as _json
            from bot.combat import CombatManager
            path = SEQUENCES_DIR / f"{name}.json"
            with open(path, encoding="utf-8") as f:
                room = _json.load(f)
            cfg = load_cfg()
            combat = CombatManager(cfg)
            room_type = room.get("room_type", "combat")
            if room_type == "click":
                self._debug_log_write("[Combat complet] Salle click → séquence simple")
                combat.execute_click_sequence(room)
            else:
                self._debug_log_write("[Combat complet] Recherche monstre...")
                started = combat.start_combat(room)
                if not started:
                    self._debug_log_write("[Combat complet] ✗ Monstre introuvable ou combat non démarré")
                    return
                self._debug_log_write("[Combat complet] Combat démarré → placement + séquence...")
                combat.run_full_fight(room)
            self._debug_log_write("[Combat complet] Terminé.")
        except Exception as e:
            self._debug_log_write(f"[Erreur combat] {e}")

    def _debug_detect_monster(self):
        name = self._debug_room_var.get()
        if not name:
            self._debug_log_write("[Monstre] Sélectionnez une salle d'abord.")
            return
        try:
            import json as _json
            from bot.screen import ScreenCapture, SpriteDetector
            path = SEQUENCES_DIR / f"{name}.json"
            with open(path, encoding="utf-8") as f:
                room = _json.load(f)
            sprites = room.get("monster_sprites", [])
            if not sprites:
                self._debug_log_write(f"[Monstre] Salle '{name}' sans sprites configurés.")
                return
            self._debug_log_write(f"[Monstre] Recherche dans '{name}' — {len(sprites)} sprite(s)...")
            capture = ScreenCapture()
            detector = SpriteDetector()
            screen = capture.grab_cv2()
            pos = detector.find_best_sprite(screen, sprites, threshold=0.70)
            if pos:
                self._debug_log_write(f"[Monstre] ✓ Trouvé à {pos}")
            else:
                self._debug_log_write("[Monstre] ✗ Aucun sprite détecté (seuil 0.70)")
                for sp in sprites:
                    result = detector._find_with_score(screen, sp)
                    if result:
                        self._debug_log_write(f"  {Path(sp).name} → score={result[2]:.3f}")
                    else:
                        self._debug_log_write(f"  {Path(sp).name} → introuvable")
        except Exception as e:
            self._debug_log_write(f"[Erreur monstre] {e}")

    def _debug_sprite_visual(self):
        """Debug visuel : screenshot annoté avec tous les matchs de sprites.
        Affiche les scores par sprite/échelle et ouvre l'image annotée.
        """
        name = self._debug_room_var.get()
        if not name:
            self._debug_log_write("[Debug visuel] Sélectionnez une salle d'abord.")
            return
        self._debug_log_write("[Debug visuel] Screenshot dans 1.5s — passez sur Dofus !")
        self.root.after(1500, lambda: self._do_debug_sprite_visual(name))

    def _do_debug_sprite_visual(self, name: str):
        try:
            import json as _json
            import cv2
            from bot.screen import ScreenCapture, SpriteDetector
            import numpy as np

            path = SEQUENCES_DIR / f"{name}.json"
            with open(path, encoding="utf-8") as f:
                room = _json.load(f)
            sprites = room.get("monster_sprites", [])
            if not sprites:
                self._debug_log_write(f"[Debug visuel] Salle '{name}' sans sprites configurés.")
                return

            capture = ScreenCapture()
            detector = SpriteDetector()
            screen = capture.grab_cv2()
            annotated = screen.copy()

            cfg_path = Path("config/settings.json")
            with open(cfg_path, encoding="utf-8") as f:
                cfg = _json.load(f)
            search_region = cfg.get("combat", {}).get("grid_region")
            threshold = cfg.get("combat", {}).get("sprite_precombat_threshold", 0.82)

            if search_region:
                x1r, y1r, x2r, y2r = search_region
            else:
                x1r, y1r = 0, 0
                x2r = screen.shape[1]
                y2r = screen.shape[0]

            roi = screen[y1r:y2r, x1r:x2r]
            gray_roi = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)

            self._debug_log_write(f"[Debug visuel] {len(sprites)} sprite(s), "
                                  f"seuil={threshold}, {len(detector._SCALES_PRECOMBAT)} échelles")
            self._debug_log_write(f"[Debug visuel] Région : ({x1r},{y1r}) → ({x2r},{y2r})")

            colors = [
                (0, 255, 0),    # vert
                (255, 0, 0),    # bleu
                (0, 165, 255),  # orange
                (255, 0, 255),  # magenta
                (0, 255, 255),  # jaune
                (255, 255, 0),  # cyan
            ]

            for sp_idx, sp_path in enumerate(sprites):
                sp_name = Path(sp_path).name
                if not Path(sp_path).exists():
                    self._debug_log_write(f"  {sp_name} — FICHIER MANQUANT")
                    continue

                tpl_bgr = cv2.imread(str(sp_path))
                if tpl_bgr is None:
                    self._debug_log_write(f"  {sp_name} — lecture impossible")
                    continue

                base_gray = cv2.cvtColor(tpl_bgr, cv2.COLOR_BGR2GRAY)
                orig_h, orig_w = base_gray.shape[:2]
                color = colors[sp_idx % len(colors)]

                best_val = 0.0
                best_loc = (0, 0)
                best_scale = 1.0
                best_w, best_h = orig_w, orig_h

                for scale in detector._SCALES_PRECOMBAT:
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
                        best_scale = scale
                        best_w, best_h = new_w, new_h

                status = "✓" if best_val >= threshold else "✗"
                self._debug_log_write(
                    f"  {status} {sp_name:30s}  score={best_val:.3f}  "
                    f"échelle={best_scale:.3f}  (seuil={threshold})")

                # Ne dessiner que les matchs potentiellement intéressants (>0.60)
                if best_val >= 0.60:
                    rx = x1r + best_loc[0]
                    ry = y1r + best_loc[1]
                    thickness = 3 if best_val >= threshold else 1
                    cv2.rectangle(annotated, (rx, ry), (rx + best_w, ry + best_h),
                                  color, thickness)
                    label = f"{sp_name[:20]} {best_val:.2f}"
                    label_y = max(ry - 8, 15)
                    cv2.putText(annotated, label, (rx, label_y),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)

            # Dessiner la zone de recherche
            cv2.rectangle(annotated, (x1r, y1r), (x2r, y2r), (128, 128, 128), 1)

            # Aussi tester le find_best_sprite complet
            result = detector.find_best_sprite(screen, sprites, threshold, search_region)
            if result:
                cx, cy = result
                cv2.circle(annotated, (cx, cy), 20, (0, 0, 255), 3)
                cv2.putText(annotated, "CIBLE", (cx + 25, cy + 5),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 255), 2)
                self._debug_log_write(f"[Debug visuel] → Le bot cliquerait ici : ({cx}, {cy})")
            else:
                self._debug_log_write(f"[Debug visuel] → Aucun match au-dessus du seuil {threshold}")

            # Sauvegarder et ouvrir
            out_path = Path("data") / "debug_sprites.png"
            cv2.imwrite(str(out_path), annotated)
            self._debug_log_write(f"[Debug visuel] Image sauvegardée : {out_path}")

            import subprocess
            subprocess.Popen(["start", "", str(out_path.resolve())], shell=True)

        except Exception as e:
            import traceback as _tb
            self._debug_log_write(f"[Erreur debug visuel] {e}")
            self._debug_log_write(_tb.format_exc())

    def _debug_detect_combat_over(self):
        try:
            from bot.screen import ScreenCapture, TemplateMatcher
            capture = ScreenCapture()
            matcher = TemplateMatcher()
            screen = capture.grab_cv2()
            cfg = load_cfg()
            # Fin de combat = fenêtre de loot visible
            loot_tpl = cfg.get("loot", {}).get("window_template", "")
            if loot_tpl and Path(loot_tpl).exists():
                pos = matcher.find(screen, loot_tpl, threshold=0.70)
                result = f"✓ Fenêtre loot détectée à {pos}" if pos else "✗ Fenêtre loot non détectée"
            else:
                result = "✗ Template loot_window non configuré (Calibration UI)"
            self._debug_log_write(f"[Fin combat] {result}")
        except Exception as e:
            self._debug_log_write(f"[Erreur fin combat] {e}")

    def _debug_detect_my_turn(self):
        try:
            import cv2
            import numpy as np
            from bot.screen import ScreenCapture, TemplateMatcher
            from pathlib import Path as _Path
            capture = ScreenCapture()
            matcher = TemplateMatcher()
            screen = capture.grab_cv2()
            cfg = load_cfg()
            tpl_path = cfg.get("templates", {}).get("my_turn", "data/templates/ui/my_turn.png")
            if not _Path(tpl_path).exists():
                self._debug_log_write("[Mon tour] ✗ Template my_turn non capturé (Calibration UI)")
                return

            # Étape 1 : trouver le portrait
            pos = matcher.find(screen, tpl_path, threshold=0.65)
            if not pos:
                self._debug_log_write("[Mon tour] ✗ Portrait non trouvé sur l'écran (score < 0.65)")
                return
            cx, cy = pos
            self._debug_log_write(f"[Mon tour] Portrait trouvé à ({cx}, {cy})")

            # Étape 2 : compter les pixels orange autour
            tpl_img = cv2.imread(tpl_path)
            th, tw = tpl_img.shape[:2]
            margin = 6
            x1 = max(0, cx - tw // 2 - margin)
            y1 = max(0, cy - th // 2 - margin)
            x2 = min(screen.shape[1], cx + tw // 2 + margin)
            y2 = min(screen.shape[0], cy + th // 2 + margin)
            roi = screen[y1:y2, x1:x2]
            hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
            orange_px = int(cv2.inRange(hsv,
                np.array([10, 150, 150]), np.array([25, 255, 255])).sum() // 255)
            seuil = cfg.get("combat", {}).get("my_turn_orange_pixels", 50)
            verdict = "✓ OUI" if orange_px >= seuil else "✗ NON"
            self._debug_log_write(
                f"[Mon tour] {verdict} — pixels orange = {orange_px} (seuil = {seuil})")
        except Exception as e:
            self._debug_log_write(f"[Erreur mon tour] {e}")

    def _debug_run_bank(self):
        self._debug_log_write("[Banque] Démarrage dans 3s...")
        self.root.after(3000, self._do_debug_run_bank)

    def _do_debug_run_bank(self):
        import threading
        import logging as _logging

        class WidgetHandler(_logging.Handler):
            def __init__(self, cb):
                super().__init__()
                self._cb = cb
            def emit(self, record):
                self._cb(self.format(record))

        handler = WidgetHandler(self._debug_log_write)
        handler.setFormatter(_logging.Formatter("%(name)s — %(message)s"))
        bot_logger = _logging.getLogger("bot")
        bot_logger.addHandler(handler)
        bot_logger.setLevel(_logging.DEBUG)

        def run():
            try:
                from bot.bank import BankManager
                cfg = load_cfg()
                bm  = BankManager()
                actions = bm.load_cfg().get("actions", [])
                if not actions:
                    self._debug_log_write("[Banque] ✗ Séquence vide — configurer dans l'onglet 'Retour banque'")
                    return
                self._debug_log_write(f"[Banque] {len(actions)} action(s) — compteur NON incrémenté")
                bm.execute_bank_sequence()
                self._debug_log_write("[Banque] Terminé.")
            except Exception as e:
                self._debug_log_write(f"[Erreur banque] {e}")
                import traceback as _tb
                self._debug_log_write(_tb.format_exc())
            finally:
                bot_logger.removeHandler(handler)

        threading.Thread(target=run, daemon=True).start()

    def _debug_run_auto_combat(self):
        self._debug_log_write("[Auto-combat] Démarrage dans 3s...")
        self._debug_auto_stop_btn.config(text="⏹ Arrêter", command=self._debug_stop_auto_combat)
        self.root.after(3000, self._do_debug_auto_combat)

    def _debug_stop_auto_combat(self):
        if hasattr(self, "_debug_stop_event"):
            self._debug_stop_event.set()
        self._debug_log_write("[Auto-combat] Arrêt demandé...")

    def _do_debug_auto_combat(self):
        import logging as _logging
        import threading

        self._debug_stop_event = threading.Event()

        class WidgetHandler(_logging.Handler):
            def __init__(self, callback):
                super().__init__()
                self._cb = callback
            def emit(self, record):
                self._cb(self.format(record))

        handler = WidgetHandler(self._debug_log_write)
        handler.setFormatter(_logging.Formatter("%(name)s — %(message)s"))
        bot_logger = _logging.getLogger("bot")
        bot_logger.addHandler(handler)
        bot_logger.setLevel(_logging.DEBUG)

        stop = self._debug_stop_event

        def run():
            try:
                from bot.combat import CombatManager
                cfg = load_cfg()
                combat = CombatManager(cfg)
                combat.stop_event = stop  # injecté dans CombatManager
                # Charger la salle sélectionnée pour les sprites
                room_name = self._debug_room_var.get()
                room = None
                if room_name:
                    room_path = SEQUENCES_DIR / f"{room_name}.json"
                    if room_path.exists():
                        with open(room_path, encoding="utf-8") as f:
                            room = json.load(f)
                        n_sprites = len(room.get("monster_sprites", []))
                        self._debug_log_write(f"[Auto-combat] Salle '{room_name}' — {n_sprites} sprite(s)")
                    else:
                        self._debug_log_write(f"[Auto-combat] Salle '{room_name}' introuvable")
                else:
                    self._debug_log_write("[Auto-combat] ⚠ Aucune salle sélectionnée — sprites manquants")
                self._debug_log_write("[Auto-combat] Démarré — cliquez Arrêter pour stopper")
                combat.fourbe_loop()
                self._debug_log_write("[Auto-combat] Terminé.")
            except Exception as e:
                self._debug_log_write(f"[Erreur] {e}")
            finally:
                bot_logger.removeHandler(handler)
                self.root.after(0, lambda: self._debug_auto_stop_btn.config(
                    text="▶ Auto-combat (3s)", command=self._debug_run_auto_combat))

        threading.Thread(target=run, daemon=True).start()

    # ── Utilitaire ───────────────────────────────────────────────────────────

    def _refresh_text(self, widget: tk.Text, actions: list):
        widget.config(state=tk.NORMAL)
        widget.delete(1.0, tk.END)
        for i, a in enumerate(actions):
            widget.insert(tk.END,
                f"{i+1:3d}. ({a.get('x',0):4d}, {a.get('y',0):4d})  délai={a.get('delay',0):.2f}s\n")
        widget.see(tk.END)
        widget.config(state=tk.DISABLED)


if __name__ == "__main__":
    root = tk.Tk()
    RecorderApp(root)
    root.mainloop()
