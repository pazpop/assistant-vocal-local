"""Outils des réveils et rappels exposés au LLM, et détection de la demande.

Le LLM ne fait que recopier ce qui est dit (heure, jour, durée) : la date est
calculée dans alarmes.py, un petit modèle se trompe dans ce calcul."""
import re

from date_time import JOURS

REPETITIONS = {
    "tous les jours": [0, 1, 2, 3, 4, 5, 6],
    "en semaine": [0, 1, 2, 3, 4],
    "le week-end": [5, 6],
    "chaque semaine": [],  # le jour nommé, voir GestionnaireAlarmes
}

_TYPE = {"type": "string", "enum": ["reveil", "rappel"]}
_HEURE = {"type": "string", "description": "Heure sur 24 h, HH:MM (« 7 heures du soir » -> 19:00, « midi » -> 12:00)."}

# lister_alarmes en premier : outil de repli de llm.ask_tool_direct, il ne change rien.
ALARMES_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lister_alarmes",
            "description": "Donne les réveils et rappels prévus.",
            "parameters": {"type": "object", "properties": {"type": _TYPE}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "programmer_alarme",
            "description": (
                "Programme un réveil (« réveille-moi à 7 h ») ou un rappel (« rappelle-moi dans "
                "20 minutes de sortir le gâteau »). Ne remplis que ce qui est dit : soit "
                "dans_minutes, soit heure, avec jour ou date seulement s'ils sont nommés. "
                "N'invente jamais une heure."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "type": _TYPE,
                    "texte": {
                        "type": "string",
                        "description": "Rappel seulement : la chose à rappeler, à l'infinitif (« sortir le gâteau »).",
                    },
                    "dans_minutes": {
                        "type": "integer",
                        "description": "Délai en minutes, seulement si on dit « dans... » (« dans 2 heures » -> 120).",
                    },
                    "jour": {"type": "string", "enum": ["aujourd'hui", "demain", "après-demain", *JOURS]},
                    "date": {"type": "string", "description": "JJ/MM, seulement pour une date nommée (« le 15 janvier » -> 15/01)."},
                    "heure": _HEURE,
                    "repetition": {
                        "type": "string",
                        "enum": list(REPETITIONS),
                        "description": "Seulement si on demande une répétition ; « tous les lundis » -> chaque semaine, jour lundi.",
                    },
                },
                # Rien d'obligatoire : le LLM poserait sinon ses propres questions (« quelle
                # lumière ? » pour « rappelle-moi d'éteindre la lumière »). Ce qui manque est
                # demandé par GestionnaireAlarmes.
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "annuler_alarme",
            "description": "Supprime un réveil ou un rappel. Ne remplis que ce qui est dit.",
            "parameters": {
                "type": "object",
                "properties": {
                    "type": _TYPE,
                    "heure": _HEURE,
                    "texte": {"type": "string", "description": "Mots du rappel visé (« le gâteau »)."},
                    # Un booléen « toutes » était mis à vrai même pour « annule mon réveil ».
                    "combien": {
                        "type": "string",
                        "enum": ["une seule", "toutes"],
                        "description": "« annule mon réveil » -> une seule ; « annule tous mes réveils » -> toutes.",
                    },
                },
                "required": [],
            },
        },
    },
]

_DEMANDE = re.compile(
    r"\b(?:réveille[rz]?[ -](?:moi|nous)|(?:me|nous) réveiller|réveils?|alarmes?|rappels?|(?:me|nous) rappeler"
    # « rappelle-moi ce que tu as dit » est une question sur la conversation.
    r"|rappelle[rz]?[ -](?:moi|nous)(?! (?:ce qu|(?:comment|quel|quelle|quels|quelles|qui|où|pourquoi|combien|ton|ta)\b)))\b"
)


def demande_alarme(texte: str) -> bool:
    """Détecte si une phrase transcrite concerne un réveil ou un rappel."""
    return _DEMANDE.search(texte.lower()) is not None
