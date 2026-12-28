"""Tests pour la logique de routage et d'outils de main.py (routes directes,
outils disponibles) — le découpage en phrases, lui, est dans test_phrases.py.
"""
from unittest.mock import Mock, patch

import config
from alarmes_outils import ALARMES_TOOLS
from llm import LanguageModel
from main import (
    AU_REVOIR,
    choisir_reponse,
    construire_outils,
    construire_routes_directes,
    construire_system_prompt,
    repondre_satellite,
)
from timer import TimerManager
from weather_alerts import ALERT_TOOLS
from weather import WEATHER_TOOLS


def test_construire_routes_directes_priorise_alerte_avant_meteo():
    """"alerte météo" contient le mot "météo" : si la route météo était
    vérifiée en premier, une question d'alerte serait mal aiguillée vers
    l'outil météo (mauvaise réponse, jamais celle demandée)."""
    with patch("timer.threading.Timer"):
        gestionnaire = TimerManager(on_expire=lambda label, origine: None)
        routes = construire_routes_directes(
            ha_client=None,
            weather_client=Mock(),
            timer_manager=gestionnaire,
            alertes_client=Mock(),
        )

    matcher, _executeur = routes[0]
    assert matcher("Y a-t-il une alerte météo ?") == ALERT_TOOLS


def test_construire_routes_directes_ignore_les_clients_absents():
    with patch("timer.threading.Timer"):
        gestionnaire = TimerManager(on_expire=lambda label, origine: None)
        routes = construire_routes_directes(
            ha_client=None, weather_client=None, timer_manager=gestionnaire, alertes_client=None
        )

    assert not any(matcher("météo") == WEATHER_TOOLS for matcher, _ in routes)


def test_construire_outils_noms_uniques_avec_tous_les_clients():
    """Garde-fou : si deux modules déclarent un outil de même nom, le
    dispatch de l'un écraserait silencieusement celui de l'autre :
    construire_outils() lève alors une ValueError. Cas le plus chargé : tous
    les clients présents à la fois."""
    with patch("timer.threading.Timer"):
        gestionnaire = TimerManager(on_expire=lambda label, origine: None)
        construire_outils(
            ha_client=Mock(),
            weather_client=Mock(),
            timer_manager=gestionnaire,
            alertes_client=Mock(),
        )  # ne doit pas lever


def test_construire_outils_dispatche_les_trois_outils_minuteur():
    """construire_outils() n'est utilisé que par le chemin de repli générique
    (ask_with_tools, sans trigger dédié) : si son dispatch ne connaît pas un
    nom d'outil que TIMER_TOOLS expose bien (lister_minuteurs, annuler_minuteur),
    le LLM reçoit "Outil indisponible" au lieu d'une vraie réponse."""
    with patch("timer.threading.Timer"):
        gestionnaire = TimerManager(on_expire=lambda label, origine: None)
        gestionnaire.demarrer(60, "")

        _tools, executer_outil = construire_outils(
            ha_client=None, weather_client=None, timer_manager=gestionnaire, alertes_client=None
        )

        assert "minuteur 1" in executer_outil("lister_minuteurs", {})
        assert "arrêté" in executer_outil("annuler_minuteur", {"cible": "1"})


def test_parler_en_flux_pose_la_sentinelle_meme_si_le_llm_plante():
    """Sans sentinelle, le thread lecteur attend à vie et l'utilisateur
    n'entend rien après une erreur (Ollama arrêté...)."""
    import queue

    import pytest

    from main import parler_en_flux

    def flux_qui_plante():
        yield "Bonjour. "
        raise ConnectionError("Ollama arrêté")

    tts = Mock()
    tts.synthesize.return_value = "audio"
    file_audio = queue.Queue()

    with pytest.raises(ConnectionError):
        parler_en_flux(flux_qui_plante(), tts, file_audio)

    assert [file_audio.get_nowait(), file_audio.get_nowait()] == ["audio", None]


def test_sous_verrou_libere_le_verrou_si_le_flux_est_abandonne():
    import threading

    from main import sous_verrou

    verrou = threading.Lock()
    flux = sous_verrou(verrou, iter(["a", "b"]))
    assert next(flux) == "a"
    assert verrou.locked()

    flux.close()  # le client s'est déconnecté en cours de route
    assert not verrou.locked()


def test_les_minuteurs_d_un_satellite_gardent_son_origine():
    with patch("timer.threading.Timer") as mock_timer:
        appels = []
        gestionnaire = TimerManager(on_expire=lambda label, origine: appels.append(origine))
        _, executer_outil = construire_outils(
            ha_client=None, weather_client=None, timer_manager=gestionnaire,
            alertes_client=None, origine="cuisine",
        )
        executer_outil("demarrer_minuteur", {"secondes": 5})
        _, callback_expiration = mock_timer.call_args[0]

    callback_expiration()
    assert appels == ["cuisine"]


def test_system_prompt_n_annonce_que_les_modules_actifs():
    """Un module désactivé ne doit jamais être annoncé au LLM : sinon il
    inventerait la réponse (ex: une météo) faute d'outil pour la donner."""
    prompt = construire_system_prompt(ha_client=None, weather_client=None, alertes_client=None)
    assert config.LLM_PROMPT_METEO not in prompt
    assert config.LLM_PROMPT_ALERTES not in prompt
    assert "Home Assistant" not in prompt
    assert config.LLM_PROMPT_MINUTEUR in prompt

    ha = Mock()
    ha.lister_appareils.return_value = [{"entity_id": "light.salon", "attributes": {"friendly_name": "Salon"}}]
    prompt = construire_system_prompt(ha_client=ha, weather_client=Mock(), alertes_client=Mock())
    assert "- light.salon : Salon" in prompt
    assert config.LLM_PROMPT_METEO in prompt
    assert config.LLM_PROMPT_ALERTES in prompt


def test_oublie_tout_efface_l_historique_meme_depuis_un_satellite():
    """choisir_reponse est le chemin commun au micro du PC et aux satellites.
    L'effacement attend la lecture du flux, donc le verrou (voir sous_verrou) :
    sinon une réponse en cours ailleurs se réenregistrerait juste après."""
    llm = LanguageModel(system_prompt="sys", model="test")
    llm.history = [{"role": "user", "content": "secret"}]

    reponse = choisir_reponse("Oublie tout", llm, [], [], lambda nom, arguments: "")
    assert llm.history
    assert list(reponse) == [config.MEMORY_RESET_CONFIRMATION]
    assert llm.history == []


def test_merci_depuis_un_satellite_ne_passe_pas_par_le_llm():
    llm = Mock()
    assert list(repondre_satellite("Merci, bonne nuit", llm, [], [], lambda nom, arguments: "")) == [AU_REVOIR]
    assert not llm.mock_calls


def test_rappel_passe_avant_la_domotique_et_la_meteo():
    """« Rappelle-moi d'éteindre la lumière à 22 h » ne doit rien éteindre."""
    alarmes = Mock()
    routes = construire_routes_directes(Mock(), Mock(), Mock(), Mock(), origine="salon", alarmes=alarmes)
    for question in ("Rappelle-moi d'éteindre la lumière à 22 heures", "Rappelle-moi demain de regarder la météo"):
        outils, executeur = next((o, e) for matcher, e in routes if (o := matcher(question)) is not None)
        assert outils == ALARMES_TOOLS
        executeur("lister_alarmes", {})
        alarmes.executer_outil.assert_called_with("lister_alarmes", {}, origine="salon")
