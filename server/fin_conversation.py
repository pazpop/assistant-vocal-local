"""Reconnaît la phrase qui termine la conversation (« merci », « bonne nuit »)."""
import re

AU_REVOIR = "À la prochaine !"

_FORMULES = re.compile(
    r"\b(?:merci|c est (?:tout|bon)|(?:ce|ça) sera tout|ça ira|rien d autre|laisse tomber|au revoir"
    r"|bonne (?:nuit|soirée|journée)|à (?:demain|bientôt|plus(?: tard)?)"
    r"|stop|arrête(?: toi)?|tu peux (?:t )?arrêter)\b"
)
# Seuls mots admis autour d'une formule. Pas « oui » : « oui merci » répond à une question.
_POLITESSES = {
    "alors", "beaucoup", "bien", "bon", "d", "accord", "et", "génial", "gentil", "hey", "c", "est",
    "non", "ok", "okay", "parfait", "pour", "super", "toi", "très", "voilà",
}

_NOM = re.compile(r"\bj[ae]rv\w*")  # « Jarvis », que Whisper écrit parfois « Jarvie » ou « Jervis »


def demande_fin_conversation(texte: str) -> bool:
    """Vrai si la phrase n'est qu'un au revoir. « Merci Jarvis, quelle heure
    est-il ? » reste une question : la fermer la perdrait."""
    if "?" in texte:
        return False
    mots = " ".join(re.findall(r"\w+", texte.lower()))
    mots = _NOM.sub(" ", mots)
    reste, formules = _FORMULES.subn(" ", mots)
    return formules > 0 and set(reste.split()) <= _POLITESSES
