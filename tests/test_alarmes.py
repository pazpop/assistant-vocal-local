"""Tests pour alarmes.py et alarmes_outils.py : calcul des échéances,
enregistrement sur disque et sonnerie, sans son ni attente réelle."""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import config
from alarmes import GestionnaireAlarmes
from alarmes_outils import demande_alarme

FUSEAU = ZoneInfo(config.LOCATION_TIMEZONE)
LUNDI_10H = datetime(2026, 12, 28, 10, 0, tzinfo=FUSEAU)


class Banc:
    """Un gestionnaire avec une horloge réglable et les annonces notées."""

    def __init__(self, chemin):
        self.maintenant = LUNDI_10H
        self.annonces = []
        self.chemin = chemin
        self.redemarrer()

    def redemarrer(self):
        self.gestionnaire = GestionnaireAlarmes(self._annoncer, self.chemin, lambda: self.maintenant)

    def _annoncer(self, message, origine):
        self.annonces.append((message, origine))
        self.gestionnaire.arreter_sonnerie(origine)  # « Hey Jarvis » dès la première sonnerie

    def dire(self, type_="reveil", origine=None, **arguments):
        return self.gestionnaire.executer_outil("programmer_alarme", {"type": type_, **arguments}, origine)

    def aller_a(self, *date):
        self.maintenant = datetime(*date, tzinfo=FUSEAU)
        for fil in self.gestionnaire.verifier():
            fil.join(timeout=5)

    def lister(self):
        return self.gestionnaire.executer_outil("lister_alarmes", {})


@pytest.fixture
def banc(tmp_path):
    return Banc(tmp_path / "donnees" / "alarmes.json")


@pytest.mark.parametrize(
    "arguments, attendu",
    [
        ({"heure": "07:00"}, "demain à 7 heures"),  # déjà passé aujourd'hui
        ({"heure": "13:45"}, "aujourd'hui à 13 heures 45"),
        ({"heure": "7h05", "jour": "demain"}, "demain à 7 heures 5"),
        ({"heure": "7", "jour": "après-demain"}, "mercredi 30 décembre à 7 heures"),
        ({"heure": "07:00", "jour": "samedi"}, "samedi 2 janvier à 7 heures"),
        ({"heure": "07:00", "jour": "lundi"}, "lundi 4 janvier à 7 heures"),
        ({"heure": "11:00", "jour": "lundi"}, "aujourd'hui à 11 heures"),
        ({"heure": "09:00", "date": "15/01"}, "vendredi 15 janvier à 9 heures"),
        ({"dans_minutes": 90}, "aujourd'hui à 11 heures 30"),
        ({"heure": "06:45", "repetition": "en semaine"}, "en semaine à 6 heures 45"),
        ({"heure": "07:00", "repetition": "tous les jours"}, "tous les jours à 7 heures"),
        ({"heure": "20:00", "repetition": "chaque semaine", "jour": "jeudi"}, "tous les jeudis à 20 heures"),
    ],
)
def test_programmer_redit_l_heure_calculee(banc, arguments, attendu):
    assert banc.dire(**arguments) == f"Réveil réglé {attendu}."


@pytest.mark.parametrize(
    "arguments", [{}, {"heure": "25:00"}, {"heure": "bientôt"}, {"heure": "09:00", "date": "31/02"}, {"dans_minutes": -5}]
)
def test_heure_absente_ou_impossible_ne_programme_rien(banc, arguments):
    assert banc.dire(**arguments).endswith("?")
    assert banc.lister() == "Tu n'as aucun réveil ni rappel."


def test_rappel_sans_texte_demande_quoi_rappeler(banc):
    assert banc.dire("rappel", dans_minutes=5).endswith("?")


def test_reveil_sonne_une_fois_sur_l_appareil_qui_l_a_demande(banc):
    banc.dire(heure="07:00", origine="chambre")
    banc.aller_a(2026, 12, 29, 6, 59, 59)
    assert banc.annonces == []
    banc.aller_a(2026, 12, 29, 7, 0)
    banc.aller_a(2026, 12, 29, 7, 1)
    assert banc.annonces == [("Il est 7 heures, c'est l'heure de te réveiller.", "chambre")]


def test_reveil_en_semaine_saute_le_week_end(banc):
    banc.dire(heure="07:00", repetition="en semaine")
    banc.aller_a(2027, 1, 1, 6, 0)  # PC éteint depuis lundi : pas de vieux réveil
    nombre = []
    for jour in (1, 2, 3, 4):  # du vendredi au lundi
        banc.aller_a(2027, 1, jour, 7, 0)
        nombre.append(len(banc.annonces))
    assert nombre == [1, 1, 1, 2]


def test_les_alarmes_survivent_a_un_redemarrage(banc):
    banc.dire("rappel", texte="sortir le gâteau", dans_minutes=20, origine="cuisine")
    banc.redemarrer()
    banc.aller_a(2026, 12, 28, 10, 20)
    assert banc.annonces == [("Rappel : sortir le gâteau.", "cuisine")]
    banc.redemarrer()
    assert banc.lister() == "Tu n'as aucun réveil ni rappel."


def test_pc_eteint_un_rappel_manque_est_annonce_pas_un_vieux_reveil(banc):
    banc.dire("rappel", texte="appeler le garage", heure="14:00")
    banc.dire(heure="13:00")
    banc.aller_a(2026, 12, 28, 18, 0)
    assert banc.annonces == [("Rappel manqué, prévu aujourd'hui à 14 heures : appeler le garage.", None)]


def test_annuler(banc):
    def annuler(**arguments):
        return banc.gestionnaire.executer_outil("annuler_alarme", arguments)

    assert annuler() == "Tu n'as aucun réveil ni rappel."
    banc.dire(heure="07:00")
    banc.dire(heure="08:00")
    banc.dire("rappel", texte="sortir le gâteau", heure="15:00")

    assert annuler(type="reveil", combien="une seule").endswith("Lequel ?")  # deux possibles : rien n'est supprimé
    assert "3 alarmes" in banc.lister()
    assert annuler(type="reveil", heure="08:00") == "J'ai supprimé : réveil demain à 8 heures."
    assert "pas trouvé" in annuler(heure="09:00")
    assert "gâteau" in annuler(texte="le gâteau")
    banc.dire(heure="09:00")
    assert annuler(type="reveil", combien="toutes") == "J'ai supprimé : réveil demain à 7 heures, réveil demain à 9 heures."
    assert banc.lister() == "Tu n'as aucun réveil ni rappel."


def test_la_sonnerie_se_repete_jusqu_a_l_arret(tmp_path, monkeypatch):
    monkeypatch.setattr("alarmes.PAUSE_ENTRE_SONNERIES_S", 0)
    annonces = []

    def annoncer(message, origine):
        annonces.append(message)
        if len(annonces) == 3:
            assert gestionnaire.arreter_sonnerie("salon") is False  # sonne ailleurs
            assert gestionnaire.arreter_sonnerie(None) is True

    maintenant = [LUNDI_10H]
    gestionnaire = GestionnaireAlarmes(annoncer, tmp_path / "a.json", lambda: maintenant[0])
    gestionnaire.executer_outil("programmer_alarme", {"type": "reveil", "dans_minutes": 1})
    maintenant[0] += timedelta(minutes=1)
    [fil] = gestionnaire.verifier()
    fil.join(timeout=5)
    assert len(annonces) == 3
    assert gestionnaire.arreter_sonnerie(None) is False


def test_fichier_illisible_mis_de_cote(banc):
    """Repartir à vide sans écraser : le contenu reste récupérable."""
    banc.dire(heure="07:00")
    banc.chemin.write_text('[{"type": ', encoding="utf-8")
    banc.redemarrer()
    assert banc.lister() == "Tu n'as aucun réveil ni rappel."
    assert banc.chemin.with_suffix(".illisible").exists()
    banc.dire(heure="08:00")
    assert len(json.loads(banc.chemin.read_text(encoding="utf-8"))) == 1


def test_demande_alarme():
    for texte in (
        "Réveille-moi à 7 heures",
        "Réveille moi demain à 6h45",
        "Mets un réveil pour 8 heures",
        "Rappelle-moi de sortir le gâteau dans 20 minutes",
        "Rappelle-nous d'éteindre la lumière à 22 heures",
        "Quels sont mes rappels ?",
        "Peux-tu me réveiller à 9 heures ?",
        "Rappelle-moi ce soir à 9 heures de fermer la porte",
    ):
        assert demande_alarme(texte), texte
    for texte in (
        "Rappelle-moi ce que tu as dit",
        "Rappelle-moi ce qu'on a décidé",
        "Rappelle-moi quel temps il fait",
        "Tu te rappelles de mon nom ?",
        "Mets un minuteur de 5 minutes",
        "Quelle heure est-il ?",
    ):
        assert not demande_alarme(texte), texte


def test_type_absent_deduit_du_texte(banc):
    assert "rappel" in banc.dire(None, texte="fermer la porte", dans_minutes=5)
    assert "Réveil" in banc.dire(None, dans_minutes=5)


def test_rappel_pendant_le_passage_a_l_heure_d_hiver(tmp_path):
    """1 h 50 + 20 minutes = 1 h 10 : la même heure, une seconde fois."""
    toronto = ZoneInfo("America/Toronto")
    maintenant = [datetime(2026, 11, 1, 1, 50, tzinfo=toronto)]
    gestionnaire = GestionnaireAlarmes(lambda *a: None, tmp_path / "a.json", lambda: maintenant[0])
    gestionnaire.executer_outil("programmer_alarme", {"type": "rappel", "texte": "x", "dans_minutes": 20})
    assert gestionnaire.verifier() == []

    maintenant[0] = datetime(2026, 11, 1, 1, 10, fold=1, tzinfo=toronto)
    assert len(gestionnaire.verifier()) == 1
    gestionnaire.arreter_sonnerie(None)
