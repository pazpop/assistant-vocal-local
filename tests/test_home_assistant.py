"""Tests pour le dispatch d'outils domotique (sans appeler un vrai serveur HA)."""
from unittest.mock import MagicMock, patch

import config
from home_assistant import HomeAssistantClient, demande_domotique


def _client_factice() -> HomeAssistantClient:
    """Construit un HomeAssistantClient sans passer par __init__ (pas de
    jeton ni de vérification réseau nécessaires pour ce test unitaire)."""
    client = HomeAssistantClient.__new__(HomeAssistantClient)
    client._appeler_service = MagicMock(return_value="ok")
    return client


def test_executer_outil_allumer():
    client = _client_factice()
    resultat = client.executer_outil("allumer", {"entity_id": "light.salon"})
    client._appeler_service.assert_called_once_with("light", "turn_on", "light.salon")
    assert resultat == "ok"


def test_executer_outil_inconnu():
    client = _client_factice()
    resultat = client.executer_outil("faire_le_cafe", {})
    assert "inconnu" in resultat.lower()


def test_executer_outil_domaine_non_autorise():
    """Le LLM ne doit pas pouvoir piloter un domaine hors light/switch
    (ex: un verrou) même s'il fournit un entity_id de ce domaine."""
    client = _client_factice()
    resultat = client.executer_outil("allumer", {"entity_id": "lock.porte_entree"})
    client._appeler_service.assert_not_called()
    assert "non autorisé" in resultat.lower()


def test_executer_outil_argument_manquant():
    client = _client_factice()
    resultat = client.executer_outil("allumer", {})
    client._appeler_service.assert_not_called()
    assert "argument manquant" in resultat.lower()


def test_appeler_service_confirmation_parlable_avec_alias():
    """La confirmation doit être directement utilisable telle quelle par
    llm.ask_tool_direct (sans reformulation LLM) : nom court si un alias est
    configuré, sinon l'entity_id brut."""
    with patch.object(config, "HA_DEVICE_ALIASES", {"light.salon_gauche": "lumière salon gauche"}):
        assert _commander("turn_on", "on", "light.salon_gauche") == "lumière salon gauche : allumé."
        assert _commander("turn_off", "off", "light.salon") == "light.salon : éteint."


def test_demande_domotique_detecte_allumer_et_eteindre():
    assert demande_domotique("Allume la lumière de la cuisine") == "allumer"
    assert demande_domotique("Peux-tu allumer le salon ?") == "allumer"
    assert demande_domotique("Éteins la lumière de la cuisine") == "eteindre"
    assert demande_domotique("Peux-tu éteindre le salon ?") == "eteindre"
    assert demande_domotique("Quel temps fait-il ?") is None


def test_demande_domotique_ignore_un_recit_ou_une_negation():
    for texte in (
        "J'ai éteint la télé hier, elle chauffait",
        "J'ai déjà éteint le salon",
        "As-tu éteint le salon ?",
        "Pourquoi le ciel s'allume pendant un orage ?",
        "La lumière qui s’allume toute seule",
        "Elle éteint toujours la radio",
        "N'allume pas la cuisine",
        "La lampe est éteinte ?",
    ):
        assert demande_domotique(texte) is None, texte


def test_demande_domotique_garde_les_ordres_courants():
    for texte, attendu in (
        ("Éteint la lumière du salon", "eteindre"),  # Whisper écrit souvent « éteint »
        ("Eteins le salon", "eteindre"),
        ("Est-ce que tu peux éteindre le salon ?", "eteindre"),
        ("On éteint tout", "eteindre"),
        ("Rallume la cuisine", "allumer"),
        ("Allumez le salon", "allumer"),
        ("S'il te plaît, allume-moi le bureau", "allumer"),
        ("J'ai éteint la télé, allume le salon", "allumer"),
        ("N'allume pas la cuisine, éteins-la", "eteindre"),
    ):
        assert demande_domotique(texte) == attendu, texte


def _commander(service: str, *etats: str | None, attente_max: float = 3) -> str:
    """Commande un appareil dont HA annonce successivement `etats` (None =
    entité inexistante) ; renvoie la phrase dite."""
    *etats, entity_id = etats
    client = HomeAssistantClient.__new__(HomeAssistantClient)
    client.base_url = "http://ha.local"
    client.verify_ssl = True
    client.headers = {}
    lectures = [
        MagicMock(status_code=404 if etat is None else 200, json=MagicMock(return_value={"state": etat}))
        for etat in etats
    ]
    with (
        patch("home_assistant.requests.post"),
        patch("home_assistant.requests.get", side_effect=lectures),
        patch("home_assistant.time.sleep"),
        patch("home_assistant.CONFIRMATION_MAX_S", attente_max),
    ):
        return client._appeler_service("light", service, entity_id)


def test_entite_inexistante_n_est_jamais_confirmee():
    """HA répond 200 même pour un entity_id qui n'existe pas."""
    assert "ne trouve pas" in _commander("turn_on", None, "light.fantome")


def test_appareil_injoignable_n_est_jamais_confirme():
    """Lampe débranchée : HA accepte l'ordre, mais rien ne s'allume."""
    assert _commander("turn_on", "unavailable", "light.salon") == "light.salon ne répond pas."


def test_etat_remonte_en_retard_est_confirme():
    assert _commander("turn_on", "off", "off", "on", "light.salon") == "light.salon : allumé."


def test_etat_jamais_atteint_n_est_pas_confirme():
    resultat = _commander("turn_on", "off", "light.salon", attente_max=0)
    assert "pas confirmé" in resultat
    assert "allumé" not in resultat
