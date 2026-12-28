"""Calcul et énoncé des échéances des réveils et rappels (voir alarmes.py)."""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from alarmes_outils import REPETITIONS
from date_time import JOURS, MOIS

DELAI_MAX_MINUTES = 7 * 24 * 60


@dataclass
class Alarme:
    type: str  # "reveil" ou "rappel"
    prochaine: datetime
    texte: str = ""
    jours: list[int] = field(default_factory=list)  # répétition (0 = lundi), vide = une seule fois
    origine: str | None = None  # zone du satellite qui l'a demandée, None = ce PC


def lire_heure(texte: str) -> tuple[int, int] | None:
    """« 07:00 », « 7h05 » ou « 7 » -> (heures, minutes)."""
    trouve = re.fullmatch(r"(\d{1,2})(?:\s*[:hH]\s*(\d{2})?)?", str(texte).strip())
    if trouve is None:
        return None
    heures, minutes = int(trouve[1]), int(trouve[2] or 0)
    return (heures, minutes) if heures < 24 and minutes < 60 else None


def dire_heure(instant: datetime) -> str:
    pluriel = "s" if instant.hour > 1 else ""
    return f"{instant.hour} heure{pluriel}" + (f" {instant.minute}" if instant.minute else "")


def dire_quand(alarme: Alarme, maintenant: datetime) -> str:
    instant = alarme.prochaine
    if alarme.jours:
        noms = {tuple(jours): nom for nom, jours in REPETITIONS.items() if jours}
        jour = noms.get(tuple(alarme.jours)) or f"tous les {JOURS[alarme.jours[0]]}s"
    else:
        ecart = (instant.date() - maintenant.date()).days
        date = f"{JOURS[instant.weekday()]} {instant.day} {MOIS[instant.month - 1]}"
        jour = {0: "aujourd'hui", 1: "demain"}.get(ecart, date)
    return f"{jour} à {dire_heure(instant)}"


def decrire(alarme: Alarme, maintenant: datetime) -> str:
    nom = "réveil" if alarme.type == "reveil" else f"rappel « {alarme.texte} »"
    return f"{nom} {dire_quand(alarme, maintenant)}"


def prochaine_occurrence(maintenant: datetime, heure: tuple[int, int], jours: list[int]) -> datetime:
    """Le premier `heure` à venir, un des `jours` (vide = n'importe lequel)."""
    for decalage in range(8):
        jour = maintenant.date() + timedelta(days=decalage)
        instant = datetime(jour.year, jour.month, jour.day, *heure, tzinfo=maintenant.tzinfo)
        if instant > maintenant and (not jours or instant.weekday() in jours):
            return instant
    raise ValueError(f"jours invalides : {jours}")


def calculer(arguments: dict, maintenant: datetime) -> tuple[datetime, list[int]] | None:
    """(prochaine sonnerie, jours de répétition), ou None si c'est incompréhensible."""
    minutes = arguments.get("dans_minutes")
    if minutes:
        if not 0 < minutes <= DELAI_MAX_MINUTES:
            return None
        instant = maintenant.astimezone(timezone.utc) + timedelta(minutes=minutes)
        return instant.astimezone(maintenant.tzinfo), []

    heure = lire_heure(arguments.get("heure") or "")
    if heure is None:
        return None

    if arguments.get("date"):
        try:
            jour, mois = (int(n) for n in arguments["date"].split("/")[:2])
            instant = datetime(maintenant.year, mois, jour, *heure, tzinfo=maintenant.tzinfo)
            return (instant if instant > maintenant else instant.replace(year=maintenant.year + 1)), []
        except ValueError:  # 31/02, ou autre chose qu'une date
            return None

    jour = arguments.get("jour")
    if jour in ("demain", "après-demain"):
        minuit = maintenant.replace(hour=0, minute=0, second=0, microsecond=0)
        maintenant = minuit + timedelta(days=1 if jour == "demain" else 2, seconds=-1)
    instant = prochaine_occurrence(maintenant, heure, [JOURS.index(jour)] if jour in JOURS else [])

    repetition = arguments.get("repetition")
    if repetition not in REPETITIONS:
        return instant, []
    jours = REPETITIONS[repetition] or [instant.weekday()]
    return prochaine_occurrence(maintenant, heure, jours), jours
