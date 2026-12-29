"""Réveils et rappels, enregistrés sur disque : ils survivent à un redémarrage,
contrairement aux minuteurs (timer.py).

Un seul thread regarde l'heure chaque seconde, plutôt qu'un threading.Timer
par alarme : une veille du PC ou un changement d'heure ne décale rien."""
import json
import os
import re
import threading
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import config
from echeances import Alarme, calculer, decrire, dire_heure, dire_quand, lire_heure, prochaine_occurrence

DUREE_SONNERIE_S = {"reveil": 300, "rappel": 60}
PAUSE_ENTRE_SONNERIES_S = 5
RETARD_MAX_REVEIL = timedelta(minutes=15)  # PC éteint : au-delà, réveiller n'a plus de sens
RETARD_RAPPEL_MANQUE = timedelta(minutes=2)  # au-delà, l'annonce dit qu'il est en retard

AUCUNE = "Tu n'as aucun réveil ni rappel."
QUELLE_HEURE = "Je n'ai pas compris quand. Pour quelle heure ?"


class GestionnaireAlarmes:
    def __init__(
        self,
        annoncer: Callable[[str, str | None], None],
        chemin: Path,
        horloge: Callable[[], datetime] = lambda: datetime.now(ZoneInfo(config.LOCATION_TIMEZONE)),
    ):
        """`annoncer(message, origine)` joue la sonnerie et le message une fois,
        sur ce PC (origine None) ou sur le satellite nommé."""
        self._annoncer = annoncer
        self._chemin = chemin
        self._horloge = horloge
        self._verrou = threading.Lock()
        self._sonneries: dict[str | None, list[threading.Event]] = {}
        self._alarmes = self._charger()

    # --- Disque ---

    def _charger(self) -> list[Alarme]:
        if not self._chemin.exists():
            return []
        try:
            donnees = json.loads(self._chemin.read_text(encoding="utf-8"))
            fuseau = self._horloge().tzinfo
            return [
                Alarme(**{**d, "prochaine": datetime.fromisoformat(d["prochaine"]).astimezone(fuseau)})
                for d in donnees
            ]
        except (ValueError, TypeError, KeyError) as exc:
            de_cote = self._chemin.with_suffix(".illisible")
            os.replace(self._chemin, de_cote)
            print(f"⚠️  Réveils et rappels illisibles ({exc!r}), mis de côté dans {de_cote.name}.")
            return []

    def _enregistrer(self) -> None:
        """Fichier temporaire puis remplacement : une coupure ne laisse pas un fichier à moitié écrit."""
        donnees = [{**asdict(a), "prochaine": a.prochaine.isoformat()} for a in self._alarmes]
        self._chemin.parent.mkdir(exist_ok=True)
        temporaire = self._chemin.with_suffix(".tmp")
        temporaire.write_text(json.dumps(donnees, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporaire, self._chemin)

    # --- Sonnerie ---

    def demarrer(self) -> None:
        """Surveille l'heure dans un thread de fond."""

        def boucle() -> None:
            while True:
                try:
                    self.verifier()
                except Exception as exc:  # noqa: BLE001 - disque plein... : les alarmes suivantes doivent sonner
                    print(f"[erreur] réveils et rappels : {exc!r}")
                time.sleep(1)

        threading.Thread(target=boucle, daemon=True).start()

    def verifier(self) -> list[threading.Thread]:
        """Fait sonner ce qui est dû. Renvoie les threads lancés (pour les tests)."""
        maintenant = self._horloge()
        with self._verrou:
            # timestamp() : au retour à l'heure d'hiver, 1 h 10 revient après 1 h 50.
            dues = [a for a in self._alarmes if a.prochaine.timestamp() <= maintenant.timestamp()]
            if not dues:
                return []
            messages = [(a, self._message(a, maintenant)) for a in dues]
            for alarme in dues:
                if alarme.jours:
                    heure = (alarme.prochaine.hour, alarme.prochaine.minute)
                    alarme.prochaine = prochaine_occurrence(maintenant, heure, alarme.jours)
                else:
                    self._alarmes.remove(alarme)
            fils = []
            for alarme, message in messages:
                if message is None:
                    continue
                arret = threading.Event()
                self._sonneries.setdefault(alarme.origine, []).append(arret)
                fil = threading.Thread(
                    target=self._sonner, args=(message, alarme.origine, DUREE_SONNERIE_S[alarme.type], arret), daemon=True
                )
                fil.start()
                fils.append(fil)
            self._enregistrer()
        return fils

    @staticmethod
    def _message(alarme: Alarme, maintenant: datetime) -> str | None:
        retard = maintenant - alarme.prochaine
        if alarme.type == "reveil":
            if retard > RETARD_MAX_REVEIL:
                return None
            return f"Il est {dire_heure(maintenant)}, c'est l'heure de te réveiller."
        if retard > RETARD_RAPPEL_MANQUE:
            return f"Rappel manqué, prévu {dire_quand(alarme, maintenant)} : {alarme.texte}."
        return f"Rappel : {alarme.texte}."

    def _sonner(self, message: str, origine: str | None, duree: float, arret: threading.Event) -> None:
        fin = time.monotonic() + duree
        try:
            while not arret.is_set() and time.monotonic() < fin:
                self._annoncer(message, origine)
                arret.wait(PAUSE_ENTRE_SONNERIES_S)
        finally:
            with self._verrou:
                en_cours = self._sonneries.get(origine, [])
                if arret in en_cours:
                    en_cours.remove(arret)

    def arreter_sonnerie(self, origine: str | None) -> bool:
        """Fait taire ce qui sonne sur cet appareil ; vrai si quelque chose sonnait."""
        with self._verrou:
            arrets = self._sonneries.pop(origine, [])
        for arret in arrets:
            arret.set()
        return bool(arrets)

    # --- Outils ---

    def executer_outil(self, nom: str, arguments: dict, origine: str | None = None) -> str:
        """Dispatch pour le LLM (même patron que TimerManager)."""
        with self._verrou:
            if nom == "programmer_alarme":
                return self._programmer(arguments, origine)
            if nom == "lister_alarmes":
                return self._lister(arguments)
            if nom == "annuler_alarme":
                return self._annuler(arguments)
        return f"Outil alarme inconnu : {nom}"

    def _programmer(self, arguments: dict, origine: str | None) -> str:
        texte = (arguments.get("texte") or "").strip(" .")
        type_ = arguments.get("type") or ("rappel" if texte else "reveil")
        if type_ == "rappel" and not texte:
            return "Que dois-je te rappeler, et quand ?"
        maintenant = self._horloge()
        calcul = calculer(arguments, maintenant)
        if calcul is None:
            return QUELLE_HEURE
        alarme = Alarme(type_, calcul[0], texte, calcul[1], origine)
        self._alarmes.append(alarme)
        self._enregistrer()
        quand = dire_quand(alarme, maintenant)
        return f"Réveil réglé {quand}." if type_ == "reveil" else f"C'est noté, rappel {quand} : {texte}."

    def _choisir(self, arguments: dict) -> list[Alarme]:
        """Les alarmes qui correspondent au type, à l'heure et aux mots donnés."""
        type_, heure = arguments.get("type"), lire_heure(arguments.get("heure") or "")
        mots = set(re.findall(r"\w{4,}", (arguments.get("texte") or "").lower()))
        return sorted(
            (
                a
                for a in self._alarmes
                if (not type_ or a.type == type_)
                and (heure is None or (a.prochaine.hour, a.prochaine.minute) == heure)
                and (not mots or type_ == "reveil" or mots & set(re.findall(r"\w{4,}", a.texte.lower())))
            ),
            key=lambda a: a.prochaine,
        )

    def _enumerer(self, alarmes: list[Alarme]) -> str:
        maintenant = self._horloge()
        return ", ".join(decrire(a, maintenant) for a in alarmes)

    def _lister(self, arguments: dict) -> str:
        alarmes = self._choisir({"type": arguments.get("type")})
        if not alarmes:
            return {"reveil": "Tu n'as aucun réveil.", "rappel": "Tu n'as aucun rappel."}.get(
                arguments.get("type"), AUCUNE
            )
        if len(alarmes) == 1:
            return f"Tu as un {self._enumerer(alarmes)}."
        return f"Tu as {len(alarmes)} alarmes : {self._enumerer(alarmes)}."

    def _annuler(self, arguments: dict) -> str:
        if not self._alarmes:
            return AUCUNE
        choisies = self._choisir(arguments)
        if not choisies:
            return f"Je n'ai pas trouvé cette alarme. Tu as : {self._enumerer(self._choisir({}))}."
        if len(choisies) > 1 and arguments.get("combien") != "toutes":
            return f"Il y en a plusieurs : {self._enumerer(choisies)}. Lequel ?"
        self._alarmes = [a for a in self._alarmes if a not in choisies]
        self._enregistrer()
        return f"J'ai supprimé : {self._enumerer(choisies)}."
