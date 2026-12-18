# cff_delay_pi_viz

Deux LEDs sur un Raspberry Pi pour voir d'un coup d'œil si les trains CFF d'une ligne sont à l'heure, **une LED par sens** (A → B et B → A).

Le programme tourne en local, sans écran ni compte, avec l'horaire temps réel gratuit de [transport.opendata.ch](https://transport.opendata.ch). Toutes les 60 s, il regarde pour chaque sens tous les trains qui partent dans les **36 prochaines minutes** et garde le pire retard.

## Ce que montrent les LEDs

| LED d'un sens | Signification |
|---|---|
| Éteinte | Trains à l'heure (retard < 3 min), ou aucun train dans les 36 min |
| Allumée fixe | Petit retard : 3 à 9 min |
| Clignotante | Gros retard : 10 min ou plus |
| Les 2 clignotent en alternance | L'horaire est injoignable (réseau, API) depuis 3 essais |
| Les 2 allumées 2 s | Démarrage du programme |

Fenêtre, seuils, intervalle et GPIO se règlent dans `config.toml`.

## Matériel

- Raspberry Pi avec Pi OS Lite 64-bit (Bookworm ou plus récent) connecté à internet
- 2 LEDs de couleurs différentes (par ex. verte = A → B, jaune = B → A)
- 2 résistances de 220 à 330 Ω
- Une breadboard et des jumpers femelle-mâle

## Câblage

| LED | GPIO (BCM) | Broche physique |
|---|---|---|
| Sens A → B | GPIO17 | 11 |
| Sens B → A | GPIO27 | 13 |
| Masse commune | GND | 9 (ou 14) |

```
 broche 11 (GPIO17) ──[ 330 Ω ]──►|── LED A→B ──┐
                               (+ longue)  (− courte)
                                                 ├── broche 9 (GND)
 broche 13 (GPIO27) ──[ 330 Ω ]──►|── LED B→A ──┘
```

La patte **longue** (+) de la LED va vers la résistance et le GPIO, la patte **courte** (−) vers la masse.

## Installation sur le Pi

```bash
sudo apt install -y git
git clone https://github.com/weloic/cff_delay_pi_viz.git ~/cff_delay_pi_viz
cd ~/cff_delay_pi_viz
cp config.example.toml config.toml
nano config.toml          # indique station_a et station_b
./install.sh
```

`install.sh` installe `python3-gpiozero` et `python3-lgpio`, puis crée et démarre le service systemd `cff-led`, qui se relance tout seul au démarrage du Pi. Lance-le sans `sudo` : il le demande lui-même quand il le faut.

## Mise à jour

```bash
cd ~/cff_delay_pi_viz
git pull
./install.sh
```

`config.toml` n'est pas versionné : un `git pull` ne touche jamais tes réglages.

## Vérifier et diagnostiquer

```bash
python3 cff_led.py --once        # une mesure dans le terminal, sans LED
python3 cff_led.py --test-leds   # allume chaque LED à tour de rôle
journalctl -u cff-led -f         # journal du service en direct
sudo systemctl stop cff-led      # libère les GPIO avant --test-leds
```

`--once` affiche les trains pris en compte. Par exemple :

```
Fenêtre : 36 min à partir de 07:00
Sion -> Lausanne : petit retard : 07:02, 07:12 +4', 07:32
Lausanne -> Sion : à l'heure : 07:14, 07:20
```

Le service ne journalise que les changements d'état. Pour voir chaque mesure, ajoute `--verbose` à la ligne `ExecStart` de `cff-led.service`, puis relance `./install.sh`.

Tests du calcul (sans réseau ni GPIO) : `python3 -m unittest -v`.

Si `--test-leds` répond « permission denied » juste après l'installation, déconnecte-toi puis reconnecte-toi : `install.sh` vient peut-être d'ajouter ton utilisateur au groupe `gpio`.
