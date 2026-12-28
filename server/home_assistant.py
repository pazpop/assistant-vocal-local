"""Client minimal pour l'API REST de Home Assistant : lampes et prises,
sur le réseau local, sans cloud.

Prérequis : un jeton d'accès longue durée Home Assistant
(Profil > Sécurité > Jetons d'accès longue durée), renseigné dans
`home_assistant.token` de `config.yml` (jamais commité, jamais en dur dans
le code).
"""
import re
import time

import requests

import config

# Seuls domaines pilotables : la vraie barrière si le LLM invente un entity_id
# d'un autre domaine (ex: "lock.porte_entree").
DOMAINES_AUTORISES = {"light", "switch"}

# Beaucoup d'appareils (Zigbee, Wi-Fi...) remontent leur nouvel état avec un léger retard.
CONFIRMATION_MAX_S = 3
CONFIRMATION_INTERVALLE_S = 0.25

# Verbes d'une commande (« éteint » compris : Whisper l'écrit souvent pour
# « éteins »). Précédé de `pas_un_ordre`, le verbe raconte (« j'ai éteint »,
# « le ciel s'allume ») ou nie (« n'allume pas ») : ce n'est pas une commande.
_VERBE_DOMOTIQUE = re.compile(
    r"""(?P<pas_un_ordre>
            \b(?:ai|as|a|avons|avez|ont|est|sont|était|étaient)(?:-\w+)*\s+
                (?:(?:bien|déjà|tout|pas|jamais|encore)\s+)*
          | \b(?:je|il|elle|ils|elles|qui|ne|pas)\s+
          | \b[jns]'
        )?
        \b(?:(?P<eteindre>[ée]tein(?:s|t|dre))|(?P<allumer>r?allume[rsz]?))\b""",
    re.VERBOSE,
)


def demande_domotique(texte: str) -> str | None:
    """Détecte si une phrase transcrite demande d'allumer ou d'éteindre un
    appareil, et renvoie le nom de l'outil correspondant ('allumer' ou
    'eteindre'), ou None si ce n'est pas une demande de domotique."""
    for verbe in _VERBE_DOMOTIQUE.finditer(texte.lower().replace("’", "'")):
        if not verbe["pas_un_ordre"]:
            return "eteindre" if verbe["eteindre"] else "allumer"
    return None


# Outils exposés au LLM (format attendu par Ollama pour le tool-calling :
# https://ollama.com — un dict par outil, avec son schéma de paramètres JSON).
HA_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "allumer",
            "description": "Allume une lumière ou une prise connectée.",
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": "Identifiant Home Assistant, ex: light.salon",
                    },
                },
                "required": ["entity_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "eteindre",
            "description": "Éteint une lumière ou une prise connectée.",
            "parameters": {
                "type": "object",
                "properties": {
                    "entity_id": {
                        "type": "string",
                        "description": "Identifiant Home Assistant, ex: switch.prise_bureau",
                    },
                },
                "required": ["entity_id"],
            },
        },
    },
]


class HomeAssistantClient:
    def __init__(
        self,
        base_url: str = config.HA_BASE_URL,
        token: str = config.HA_TOKEN,
        verify_ssl: bool = config.HA_VERIFY_SSL,
    ):
        if not token:
            raise RuntimeError(
                "Jeton Home Assistant manquant. Crée un jeton longue durée "
                "dans Home Assistant (Profil > Sécurité > Jetons d'accès "
                "longue durée), puis renseigne-le dans 'home_assistant.token' "
                "de config.yml, à la racine du projet."
            )
        self.base_url = base_url.rstrip("/")
        self.verify_ssl = verify_ssl
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        self._verifier_connexion()

    def _verifier_connexion(self) -> None:
        """Teste tôt que la VM Home Assistant est joignable, avec un message
        clair en cas d'échec (utile quand HA n'est plus sur la même machine :
        VM éteinte, IP qui a changé, pare-feu, certificat...)."""
        url = f"{self.base_url}/api/"
        try:
            reponse = requests.get(url, headers=self.headers, timeout=5, verify=self.verify_ssl)
        except requests.exceptions.SSLError as exc:
            raise RuntimeError(
                f"Certificat SSL refusé pour {self.base_url}. Si ta VM utilise "
                "un certificat auto-signé, passe home_assistant.verify_ssl: false "
                "dans config.yml (uniquement sur un réseau local de confiance)."
            ) from exc
        except requests.exceptions.ConnectionError as exc:
            raise RuntimeError(
                f"Impossible de joindre la VM Home Assistant à {self.base_url}. "
                "Vérifie : (1) que l'IP dans home_assistant.base_url est la bonne (elle a pu "
                "changer si elle n'est pas fixe/réservée dans ton routeur), "
                "(2) que la VM est allumée et joignable (essaie `ping <IP>`), "
                "(3) qu'aucun pare-feu ne bloque le port 8123."
            ) from exc
        except requests.exceptions.Timeout as exc:
            raise RuntimeError(
                f"Délai dépassé (5s) en contactant {self.base_url}. La VM est "
                "peut-être éteinte, en veille, ou surchargée."
            ) from exc
        except requests.exceptions.RequestException as exc:  # ex: base_url vide ou sans http://
            raise RuntimeError(f"Adresse Home Assistant invalide ({self.base_url!r}) : {exc}") from exc

        if reponse.status_code == 401:
            raise RuntimeError(
                "Jeton Home Assistant refusé (401 Unauthorized). Vérifie qu'il "
                "n'a pas expiré ou été révoqué dans Home Assistant "
                "(Profil > Sécurité > Jetons d'accès longue durée)."
            )
        reponse.raise_for_status()

    def _appeler_service(self, domaine: str, service: str, entity_id: str, **extra) -> str:
        url = f"{self.base_url}/api/services/{domaine}/{service}"
        payload = {"entity_id": entity_id, **extra}
        reponse = requests.post(
            url, json=payload, headers=self.headers, timeout=5, verify=self.verify_ssl
        )
        reponse.raise_for_status()
        # Dite telle quelle (ask_tool_direct) : alias si défini, sinon entity_id.
        # Sans accord grammatical : le genre de l'appareil n'est pas connu.
        nom = config.HA_DEVICE_ALIASES.get(entity_id, entity_id)
        etat_voulu, etat_parle = ("on", "allumé") if service == "turn_on" else ("off", "éteint")

        # HA répond 200 même si rien n'a changé (entité inexistante, lampe
        # débranchée...) : seul l'état relu permet de confirmer.
        limite = time.monotonic() + CONFIRMATION_MAX_S
        while True:
            etat = self._lire_etat(entity_id)
            if etat is None:
                return f"Je ne trouve pas l'appareil {nom} dans Home Assistant."
            if etat == etat_voulu:
                return f"{nom} : {etat_parle}."
            if etat == "unavailable":
                return f"{nom} ne répond pas."
            if time.monotonic() >= limite:
                return f"{nom} : commande envoyée, mais l'appareil n'a pas confirmé."
            time.sleep(CONFIRMATION_INTERVALLE_S)

    def _lire_etat(self, entity_id: str) -> str | None:
        """État actuel ("on", "off", "unavailable"...), None si l'entité n'existe pas."""
        reponse = requests.get(
            f"{self.base_url}/api/states/{entity_id}",
            headers=self.headers, timeout=5, verify=self.verify_ssl,
        )
        if reponse.status_code == 404:
            return None
        reponse.raise_for_status()
        return reponse.json()["state"]

    def lister_appareils(self, domaine: str) -> list[dict]:
        """Récupère tous les appareils d'un domaine Home Assistant (ex: 'light')."""
        url = f"{self.base_url}/api/states"
        reponse = requests.get(url, headers=self.headers, timeout=5, verify=self.verify_ssl)
        reponse.raise_for_status()
        return [e for e in reponse.json() if e["entity_id"].startswith(f"{domaine}.")]

    def executer_outil(self, nom: str, arguments: dict) -> str:
        """Dispatch un appel d'outil demandé par le LLM vers l'API Home Assistant.

        C'est cette méthode qu'on passe à LanguageModel.ask_with_tools comme
        `tool_executor` : elle prend le nom de l'outil + ses arguments, et
        retourne un résultat textuel que le LLM pourra lire avant de répondre.
        """
        try:
            if nom in ("allumer", "eteindre"):
                entity_id = arguments["entity_id"]
                domaine = entity_id.split(".")[0]
                if domaine not in DOMAINES_AUTORISES:
                    return (
                        f"Domaine '{domaine}' non autorisé pour cet outil "
                        f"(seuls {', '.join(sorted(DOMAINES_AUTORISES))} sont permis)."
                    )
                service = "turn_on" if nom == "allumer" else "turn_off"
                return self._appeler_service(domaine, service, entity_id)
            return f"Outil inconnu : {nom}"
        except KeyError as exc:
            return f"Argument manquant pour l'outil '{nom}' : {exc}"
        except requests.RequestException as exc:
            return f"Erreur en contactant Home Assistant : {exc}"
