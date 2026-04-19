import ctypes
import pyautogui
import keyboard as kb
import time
import logging

_user32 = ctypes.windll.user32
_KEYEVENTF_KEYUP = 0x0002

log = logging.getLogger(__name__)

pyautogui.FAILSAFE = False  # On gère nos propres arrêts via Ctrl+C / F10
pyautogui.PAUSE = 0.0


_MOVE_SETTLE = 0.2   # délai après moveTo, avant tout clic


def _press_char(char: str):
    """Envoie WM_KEYDOWN/WM_KEYUP pour un caractère unique via VkKeyScanW.
    Prend en compte le layout clavier actif (AZERTY, etc.).
    Gère automatiquement la touche Shift si nécessaire.
    """
    result = _user32.VkKeyScanW(ord(char))
    if result == -1:
        # Caractère introuvable dans le layout → fallback write
        log.warning(f"  VkKeyScanW ne trouve pas '{char}', fallback keyboard.write()")
        kb.write(char)
        return
    vk    = result & 0xFF
    shift = (result >> 8) & 0xFF
    VK_SHIFT = 0x10
    if shift & 1:
        _user32.keybd_event(VK_SHIFT, 0, 0, 0)
        time.sleep(0.02)
    _user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.05)
    _user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
    if shift & 1:
        time.sleep(0.02)
        _user32.keybd_event(VK_SHIFT, 0, _KEYEVENTF_KEYUP, 0)


def hold_key(key: str):
    """Maintient une touche enfoncée (sans la relâcher).
    À utiliser conjointement avec release_key.
    """
    log.debug(f"Hold key: '{key}'")
    kb.press(key)


def release_key(key: str):
    """Relâche une touche précédemment enfoncée par hold_key."""
    log.debug(f"Release key: '{key}'")
    kb.release(key)


def press_key(key: str, post_delay: float = 0.2):
    """Appuie et relâche une touche.
    - Noms standards (space, escape, f1…) → pyautogui.press()
    - Caractères uniques (", é, &…) → VkKeyScanW + keybd_event (WM_KEYDOWN/UP)
    - Combinaisons nommées (ctrl+a…) → keyboard.send()
    """
    log.debug(f"Key: '{key}'")
    try:
        pyautogui.press(key)
    except Exception:
        if len(key) == 1:
            log.debug(f"  pyautogui ne connaît pas '{key}', fallback VkKeyScanW")
            _press_char(key)
        else:
            log.debug(f"  pyautogui ne connaît pas '{key}', fallback keyboard.send()")
            kb.send(key)
    time.sleep(post_delay)


def hold_key_and_click(key: str, x: int, y: int, post_delay: float = 0.15):
    """Maintient une touche enfoncée, clic gauche, puis relâche."""
    log.debug(f"Hold '{key}' + click ({x}, {y})")
    kb.press(key)
    time.sleep(0.05)
    pyautogui.moveTo(x, y, duration=0.05)
    time.sleep(_MOVE_SETTLE)
    pyautogui.click()
    time.sleep(0.05)
    kb.release(key)
    time.sleep(post_delay)


def hold_key_and_right_click(key: str, x: int, y: int, post_delay: float = 0.15):
    """Maintient une touche enfoncée, clic droit, puis relâche."""
    log.debug(f"Hold '{key}' + right_click ({x}, {y})")
    kb.press(key)
    time.sleep(0.05)
    pyautogui.moveTo(x, y, duration=0.05)
    time.sleep(_MOVE_SETTLE)
    pyautogui.rightClick()
    time.sleep(0.05)
    kb.release(key)
    time.sleep(post_delay)


def click(x: int, y: int, duration: float = 0.05, post_delay: float = 0.15):
    log.debug(f"Click ({x}, {y})")
    pyautogui.moveTo(x, y, duration=duration)
    time.sleep(_MOVE_SETTLE)
    pyautogui.click()
    time.sleep(post_delay)


def move_and_click(
    x: int,
    y: int,
    move_duration: float = 0.08,
    pre_click_delay: float = 0.1,
    post_click_delay: float = 0.15,
):
    """Déplace la souris → attend arrivée → attend délai → clique → attend.
    Utilisé pour les actions de combat où aller trop vite rate les clics.
    """
    log.debug(f"Move → ({x}, {y})")
    pyautogui.moveTo(x, y, duration=move_duration)
    time.sleep(_MOVE_SETTLE)
    time.sleep(pre_click_delay)
    log.debug(f"Click ({x}, {y})")
    pyautogui.click()
    time.sleep(post_click_delay)


def double_click(x: int, y: int, duration: float = 0.05, post_delay: float = 0.2):
    log.debug(f"Double-click ({x}, {y})")
    pyautogui.moveTo(x, y, duration=duration)
    time.sleep(_MOVE_SETTLE)
    pyautogui.doubleClick()
    time.sleep(post_delay)


def right_click(x: int, y: int, post_delay: float = 0.2):
    log.debug(f"Right-click ({x}, {y})")
    pyautogui.moveTo(x, y, duration=0.05)
    time.sleep(_MOVE_SETTLE)
    pyautogui.rightClick()
    time.sleep(post_delay)


def hotkey(*keys, post_delay: float = 0.2):
    log.debug(f"Hotkey: {keys}")
    pyautogui.hotkey(*keys)
    time.sleep(post_delay)


def park_mouse(x: int = 5, y: int = 5, wait: float = 0.3):
    """Déplace la souris vers une position neutre (haut-gauche) et attend.
    Évite que le curseur reste sur le personnage / l'UI entre deux actions.
    """
    log.debug(f"Park mouse → ({x}, {y})")
    pyautogui.moveTo(x, y, duration=0.05)
    time.sleep(_MOVE_SETTLE)
    time.sleep(wait)


def wait(seconds: float):
    time.sleep(seconds)
