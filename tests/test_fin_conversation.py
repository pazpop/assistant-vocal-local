"""Tests pour fin_conversation.py : reconnaître un au revoir sans perdre une question."""
from fin_conversation import demande_fin_conversation


def test_formules_de_fin():
    for texte in (
        "Merci Jarvis",
        "Merci, Jarvis.",
        "Merci.",
        "Merci beaucoup, c'est tout !",
        "C’est tout merci",
        "Ok merci Jarvis, bonne soirée",
        "Non merci",
        "Non, ça ira.",
        "Rien d'autre, merci",
        "Au revoir",
        "Bonne nuit Jarvis",
        "À demain",
        "C'est bon",
        "Stop",
        "Tu peux arrêter",
    ):
        assert demande_fin_conversation(texte), texte


def test_une_demande_n_est_pas_un_au_revoir():
    """Sinon la conversation se ferme et la question est perdue."""
    for texte in (
        "",
        "Ok",
        "Non",
        "Oui merci",
        "Merci, la météo demain",
        "Merci Jarvis, quelle heure est-il ?",
        "Merci Jarvis, mets un minuteur de cinq minutes",
        "Quelle est la météo pour demain merci Jarvis",
        "Arrête le minuteur",
        "Comment dit-on au revoir en anglais ?",
        "C'est bon ?",
        "Quelle heure est-il ?",
    ):
        assert not demande_fin_conversation(texte), texte


def test_jarvis_mal_transcrit():
    """Whisper écrit parfois « Jarvie » ou « Jervis »."""
    assert demande_fin_conversation("Merci Jarvie.")
    assert demande_fin_conversation("Merci, Jervis !")
