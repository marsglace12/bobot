# Dofus Féca Bot — Guide de mise en route

## 1. Installation

```bash
cd dofus-feca-bot
pip install -r requirements.txt
```

---

## 2. Enregistrements (à faire une seule fois)

Lance l'interface d'enregistrement :

```bash
python recorder.py
```

### Onglet "Séquences combat"

Pour **chaque salle** du donjon Bouftou :

1. Entre le nom de la salle (ex: `salle_1`, `salle_boss`)
2. Clique **"1. Capturer screenshot salle"** → passe vite sur Dofus dans les 1,5s
   - Ce screenshot servira à reconnaître la salle automatiquement
3. Rentre dans le combat dans cette salle
4. Clique **"2. Enregistrer séquence"** → joue ta séquence dans Dofus (glyphes, déplacements, sorts)
5. Re-clique le bouton pour arrêter
6. Clique **"Sauvegarder"**

> **Note :** La séquence prédéfinie se termine quand tu arrêtes l'enregistrement.
> Après, le bot passera automatiquement en mode auto-attaque (Attaque Naturelle).

### Onglet "Navigation"

Enregistre ces 3 chemins (noms exacts requis) :

| Nom                    | Trajet                              |
|------------------------|-------------------------------------|
| `bonta_vers_donjon`    | Depuis Bonta → entrée du donjon     |
| `sortie_vers_banque`   | Depuis l'endroit d'arrivée potion → banque |
| `banque_vers_donjon`   | Depuis la banque → entrée du donjon |

Pour chaque chemin :
1. Entre le nom
2. Clique **"Enregistrer chemin"**
3. Navigue dans Dofus (clics pour changer de carte)
4. Arrête l'enregistrement et sauvegarde

> Les longues pauses entre clics (>1s) sont automatiquement traitées comme des transitions de carte.

### Onglet "Calibration UI"

1. **Capturer les 3 templates UI** :
   - `in_combat` → screenshot quand la barre de sorts est visible
   - `my_turn` → screenshot quand c'est ton tour (sablier actif)
   - `end_combat` → screenshot de l'écran de résultats

2. **Bouton "Fin de tour"** :
   - Clique "Récup. curseur (3s)" → tu as 3s pour pointer le curseur sur le bouton de fin de tour dans Dofus
   - Clique "Sauvegarder la calibration"

---

## 3. Configurer l'ordre des salles et la potion

Ouvre `config/settings.json` et modifie :

```json
"dungeon": {
    "rooms_order": ["salle_1", "salle_2", "salle_boss"],
    ...
}
```

Et pour la potion de rappel (clic droit sur l'item dans l'inventaire) :
```json
"navigation": {
    "recall_potion_slot": [X, Y],
    ...
}
```

Et pour la banque (bouton "Déposer tout" et bouton fermer) :
```json
"bank": {
    "deposit_all_button": [X, Y],
    "close_button": [X, Y],
    ...
}
```

---

## 4. Lancer le bot

```bash
# Test en mode dry-run (logs seulement, zéro clic)
python main.py --dry

# Lancer le vrai bot
python main.py
```

**Arrêt :** Ctrl+C, ou déplacer la souris dans le coin supérieur gauche de l'écran.

---

## Structure des fichiers

```
dofus-feca-bot/
├── main.py               ← bot principal
├── recorder.py           ← interface d'enregistrement
├── config/
│   └── settings.json     ← configuration (positions UI, timings...)
├── data/
│   ├── sequences/        ← séquences de combat par salle (.json)
│   ├── nav_paths/        ← chemins de navigation (.json)
│   └── templates/        ← screenshots de référence (.png)
│       └── ui/           ← templates de l'interface Dofus
└── bot/                  ← modules internes
```

---

## Dépannage

| Problème | Solution |
|----------|----------|
| "Fenêtre Dofus introuvable" | Vérifier que Dofus est ouvert, modifier `window.title_contains` dans settings.json |
| Salle non reconnue | Re-capturer le screenshot de la salle (plus grande zone, meilleure luminosité) |
| Bot ne détecte pas "mon tour" | Re-capturer le template `my_turn` avec le sablier clairement visible |
| Attaques ratées (hors portée) | Normal, le bot passe le tour automatiquement |
| Bot trop lent | Réduire `combat.action_delay` et `navigation.map_load_wait` dans settings.json |
