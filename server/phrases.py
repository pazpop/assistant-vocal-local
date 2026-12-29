"""Découpage d'un flux de texte (fragments du LLM) en phrases complètes, et
nettoyage d'une phrase avant la synthèse vocale.

Partagé entre la boucle micro locale (main.parler_en_flux) et l'API satellite
(satellite_api) : dans les deux cas, on synthétise et joue phrase par phrase
dès qu'elle est complète, sans attendre la fin de la réponse du LLM.
"""
import re
from typing import Iterable, Iterator

FIN_DE_PHRASE = re.compile(r"([^.!?]*[.!?]+)")

_LIEN = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_TITRE_OU_PUCE = re.compile(r"^[ \t]*(?:#{1,6}|[-*+])[ \t]+", re.MULTILINE)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]+")
_BALISE_REFLEXION = re.compile(r"</?think>")  # qwen3.5 en laisse parfois échapper une
_SOULIGNE = re.compile(r"(?<!\w)_+([^_\n]+)_+(?!\w)")


def nettoyer_pour_la_voix(texte: str) -> str:
    """Retire la mise en forme Markdown que le LLM ajoute parfois (**gras**,
    *italique*, `code`, titres, puces, liens) et ses émojis : Piper les lirait
    à voix haute (« astérisque astérisque », « étoile brillante »)."""
    texte = _BALISE_REFLEXION.sub("", texte)
    texte = _EMOJI.sub("", texte)
    texte = _LIEN.sub(r"\1", texte)
    texte = _TITRE_OU_PUCE.sub("", texte)
    texte = _SOULIGNE.sub(r"\1", texte)
    texte = re.sub(r"(?<=\d)\s*\*\s*(?=\d)", " fois ", texte)  # 2*3, pas du Markdown
    texte = re.sub(r"[*`]+", "", texte)
    return re.sub(r"\s+", " ", texte).strip()


def retirer_salutation(entendu: str, salutation: str) -> str:
    """Retire du début de la transcription la salutation que le micro a captée
    sur les haut-parleurs, même sans ses premiers mots (3 mots au moins)."""
    attendus = re.findall(r"\w+", salutation.lower())
    mots = list(re.finditer(r"\w+", entendu))
    for debut in range(len(attendus) - 2):
        fin = attendus[debut:]
        if [mot.group().lower() for mot in mots[: len(fin)]] == fin:
            return entendu[mots[len(fin) - 1].end():].lstrip(" ,.;:!?…")
    return entendu


def decouper_en_phrases(fragments: Iterable[str]) -> Iterator[str]:
    """Produit chaque phrase complète dès qu'elle est terminée dans le flux,
    puis le reste éventuel (sans ponctuation finale) une fois le flux fini."""
    tampon = ""
    for fragment in fragments:
        tampon += fragment

        while (trouve := FIN_DE_PHRASE.match(tampon)):
            phrase = trouve.group(1)
            tampon = tampon[len(phrase):]
            phrase = phrase.strip()
            if phrase:
                yield phrase

    reste = tampon.strip()
    if reste:
        yield reste
