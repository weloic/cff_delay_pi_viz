#!/usr/bin/env python3
"""Moniteur de retards CFF : une LED par direction sur un Raspberry Pi.

Pour chaque sens (A -> B et B -> A), le programme regarde tous les trains qui
partent dans les prochaines minutes (36 par défaut), garde le pire retard et
pilote la LED de ce sens :

    éteinte      -> à l'heure (ou aucun train dans la fenêtre)
    allumée fixe -> petit retard (minor_delay <= retard < major_delay)
    clignotante  -> gros retard (retard >= major_delay)

Si l'API ne répond pas plusieurs fois de suite, les deux LEDs clignotent en
alternance.

Données : https://transport.opendata.ch (gratuit, sans clé API).
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
import tomllib
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, tzinfo
from itertools import cycle
from pathlib import Path

API_URL = "https://transport.opendata.ch/v1/connections"
USER_AGENT = "cff-delay-pi-viz/1.0 (+https://github.com/weloic/cff_delay_pi_viz)"
# On interroge l'horaire à partir de "maintenant - LOOKBACK" pour attraper un
# train en retard dont l'heure prévue est déjà passée mais qui n'est pas parti.
LOOKBACK_MINUTES = 15
# Maximum accepté par l'API ; largement assez pour LOOKBACK + fenêtre.
API_LIMIT = 16
HTTP_TIMEOUT = 10
ERRORS_BEFORE_ALARM = 3
MAX_BACKOFF_SECONDS = 300

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG = BASE_DIR / "config.toml"

DEFAULTS = {
    "window_minutes": 36,
    "minor_delay": 3,
    "major_delay": 10,
    "poll_seconds": 60,
    "pins": {"a_to_b": 17, "b_to_a": 27},
}

STATE_LABELS = {
    "ok": "à l'heure",
    "minor": "petit retard",
    "major": "gros retard",
}

log = logging.getLogger("cff_led")


# --------------------------------------------------------------------------
# Configuration et heure
# --------------------------------------------------------------------------


def load_config(path: Path) -> dict:
    if not path.exists():
        sys.exit(
            f"Configuration introuvable : {path}\n"
            "Copie config.example.toml en config.toml et indique tes gares."
        )
    with path.open("rb") as f:
        user = tomllib.load(f)
    cfg = {**DEFAULTS, **user}
    cfg["pins"] = {**DEFAULTS["pins"], **user.get("pins", {})}
    for key in ("station_a", "station_b"):
        if not cfg.get(key):
            sys.exit(f"'{key}' manque dans {path}")
    if cfg["minor_delay"] > cfg["major_delay"]:
        sys.exit("minor_delay doit être inférieur ou égal à major_delay")
    return cfg


def swiss_tz() -> tzinfo:
    """Fuseau de Zurich, quel que soit le fuseau configuré sur le Pi."""
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("Europe/Zurich")
    except Exception:  # pas de base tz (ex. Windows sans le paquet tzdata)
        log.warning("Fuseau Europe/Zurich indisponible, heure locale utilisée")
        return datetime.now().astimezone().tzinfo


def parse_time(value: str) -> datetime:
    # Format de l'API : 2026-12-18T09:57:00+0100
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S%z")


# --------------------------------------------------------------------------
# Horaire
# --------------------------------------------------------------------------


def fetch_connections(origin: str, destination: str, now: datetime) -> list[dict]:
    start = now - timedelta(minutes=LOOKBACK_MINUTES)
    params = [
        ("from", origin),
        ("to", destination),
        ("date", start.strftime("%Y-%m-%d")),
        ("time", start.strftime("%H:%M")),
        ("limit", str(API_LIMIT)),
        ("transportations[]", "train"),
    ]
    url = f"{API_URL}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
        data = json.load(response)
    if data.get("errors"):
        raise RuntimeError(f"Erreur de l'API : {data['errors']}")
    return data.get("connections") or []


def delay_minutes(stop: dict) -> int:
    """Retard au départ en minutes ; 0 s'il n'y a aucune prévision."""
    delay = stop.get("delay")
    if delay is not None:
        return max(0, int(delay))
    prognosis = (stop.get("prognosis") or {}).get("departure")
    if prognosis and stop.get("departure"):
        gap = parse_time(prognosis) - parse_time(stop["departure"])
        return max(0, round(gap.total_seconds() / 60))
    return 0


def trains_in_window(
    connections: list[dict], now: datetime, window_minutes: int
) -> list[tuple[datetime, int]]:
    """Trains pas encore partis et prévus d'ici `window_minutes`.

    Retourne une liste triée de (départ prévu, retard en minutes).
    """
    horizon = now + timedelta(minutes=window_minutes)
    trains = {}
    for connection in connections:
        stop = connection.get("from") or {}
        if not stop.get("departure"):
            continue
        scheduled = parse_time(stop["departure"])
        delay = delay_minutes(stop)
        expected = scheduled + timedelta(minutes=delay)
        if expected < now or scheduled > horizon:
            continue
        # Plusieurs correspondances peuvent partir avec le même train.
        trains[scheduled] = max(delay, trains.get(scheduled, 0))
    return sorted(trains.items())


def compute_state(
    connections: list[dict], now: datetime, cfg: dict
) -> tuple[str, list[tuple[datetime, int]]]:
    """Retourne ("ok" | "minor" | "major", trains pris en compte)."""
    trains = trains_in_window(connections, now, cfg["window_minutes"])
    worst = max((delay for _, delay in trains), default=0)
    if worst >= cfg["major_delay"]:
        return "major", trains
    if worst >= cfg["minor_delay"]:
        return "minor", trains
    return "ok", trains


def describe(state: str, trains: list[tuple[datetime, int]]) -> str:
    if not trains:
        return f"{STATE_LABELS[state]} (aucun train dans la fenêtre)"
    details = ", ".join(
        f"{t:%H:%M}" + (f" +{d}'" if d else "") for t, d in trains
    )
    return f"{STATE_LABELS[state]} : {details}"


def directions(cfg: dict) -> list[tuple[str, str, str]]:
    a, b = cfg["station_a"], cfg["station_b"]
    return [("a_to_b", a, b), ("b_to_a", b, a)]


def check_all(cfg: dict, tz: tzinfo) -> dict[str, tuple[str, list]]:
    """Interroge les deux sens. Lève une exception si une requête échoue."""
    now = datetime.now(tz)
    results = {}
    for key, origin, destination in directions(cfg):
        connections = fetch_connections(origin, destination, now)
        results[key] = compute_state(connections, now, cfg)
    return results


# --------------------------------------------------------------------------
# LEDs
# --------------------------------------------------------------------------


class Display:
    """Les deux LEDs (une par direction)."""

    def __init__(self, pins: dict):
        from gpiozero import LEDBoard  # import ici : --once marche sans GPIO

        self.board = LEDBoard(a_to_b=pins["a_to_b"], b_to_a=pins["b_to_a"])
        self.shown: dict[str, str] = {}
        self.alarm = False

    def show(self, key: str, state: str) -> None:
        if self.alarm:
            self._stop_alarm()
        if self.shown.get(key) == state:
            return
        led = getattr(self.board, key)
        if state == "major":
            led.blink(on_time=0.3, off_time=0.3)
        elif state == "minor":
            led.on()
        else:
            led.off()
        self.shown[key] = state

    def show_alarm(self) -> None:
        """Les deux LEDs clignotent en alternance (erreur réseau/API)."""
        if self.alarm:
            return
        self.board.off()
        self.board.source_delay = 0.5
        self.board.source = cycle([(1, 0), (0, 1)])
        self.alarm = True
        self.shown.clear()

    def _stop_alarm(self) -> None:
        self.board.source = None
        self.board.off()
        self.alarm = False

    def self_test(self, seconds: float = 2) -> None:
        self.board.on()
        threading.Event().wait(seconds)
        self.board.off()

    def close(self) -> None:
        self.board.source = None
        self.board.off()
        self.board.close()


def test_leds(cfg: dict) -> None:
    display = Display(cfg["pins"])
    wait = threading.Event().wait
    try:
        for key, origin, destination in directions(cfg):
            print(f"LED {origin} -> {destination} (GPIO{cfg['pins'][key]}) : allumée")
            getattr(display.board, key).on()
            wait(2)
            getattr(display.board, key).off()
        print("Les deux LEDs clignotent (gros retard)")
        for key, _, _ in directions(cfg):
            display.show(key, "major")
        wait(3)
        print("Clignotement alterné (erreur réseau)")
        display.show_alarm()
        wait(4)
    finally:
        display.close()
    print("Test terminé.")


# --------------------------------------------------------------------------
# Programme principal
# --------------------------------------------------------------------------


def run_once(cfg: dict, tz: tzinfo) -> int:
    try:
        results = check_all(cfg, tz)
    except Exception as exc:
        print(f"Échec de la requête : {exc}", file=sys.stderr)
        return 1
    print(f"Fenêtre : {cfg['window_minutes']} min à partir de {datetime.now(tz):%H:%M}")
    for key, origin, destination in directions(cfg):
        state, trains = results[key]
        print(f"{origin} -> {destination} : {describe(state, trains)}")
    return 0


def run_forever(cfg: dict, tz: tzinfo) -> None:
    stop = threading.Event()

    def on_signal(signum, _frame):
        log.info("Signal %s reçu, arrêt", signum)
        stop.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    display = Display(cfg["pins"])
    names = {key: f"{o} -> {d}" for key, o, d in directions(cfg)}
    errors = 0
    log.info(
        "Démarrage : %s et %s, fenêtre %s min, interrogation toutes les %s s",
        names["a_to_b"], names["b_to_a"], cfg["window_minutes"], cfg["poll_seconds"],
    )
    try:
        display.self_test()
        while not stop.is_set():
            try:
                results = check_all(cfg, tz)
            except Exception as exc:
                errors += 1
                log.warning("Requête échouée (%s de suite) : %s", errors, exc)
                if errors >= ERRORS_BEFORE_ALARM:
                    display.show_alarm()
                pause = min(cfg["poll_seconds"] * (1 + errors), MAX_BACKOFF_SECONDS)
            else:
                if errors:
                    log.info("Connexion rétablie")
                errors = 0
                for key, (state, trains) in results.items():
                    if display.shown.get(key) != state:
                        log.info("%s : %s", names[key], describe(state, trains))
                    else:
                        log.debug("%s : %s", names[key], describe(state, trains))
                    display.show(key, state)
                pause = cfg["poll_seconds"]
            stop.wait(pause)
    finally:
        display.close()
        log.info("LEDs éteintes, fin")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                        help="fichier de configuration (défaut : config.toml)")
    parser.add_argument("--once", action="store_true",
                        help="une seule mesure, affichée dans le terminal (sans LED)")
    parser.add_argument("--test-leds", action="store_true",
                        help="teste le câblage des LEDs puis quitte")
    parser.add_argument("--verbose", action="store_true",
                        help="journalise chaque mesure, pas seulement les changements")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s",
    )
    cfg = load_config(args.config)
    tz = swiss_tz()

    if args.test_leds:
        test_leds(cfg)
        return 0
    if args.once:
        return run_once(cfg, tz)
    run_forever(cfg, tz)
    return 0


if __name__ == "__main__":
    sys.exit(main())
