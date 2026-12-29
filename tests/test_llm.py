"""Tests pour llm.py : dispatch d'outils et déclenchement de on_tool_call,
avec ollama.chat entièrement mocké (aucun appel réseau ni serveur Ollama requis)."""
import json
from unittest.mock import patch

from llm import DEMANDE_DE_PRECISION, LanguageModel, _format_reponse, demande_de_reset


def _lm_factice() -> LanguageModel:
    """Construit un LanguageModel sans passer par __init__ (donc sans appel
    réseau au constructeur)."""
    lm = LanguageModel.__new__(LanguageModel)
    lm.model = "test"
    lm._system_message = {"role": "system", "content": "sys"}
    lm.history = []
    lm._question_ouverte = None
    return lm


def test_demande_de_reset_detecte_les_phrases_connues():
    assert demande_de_reset("Hey Jarvis, oublie tout stp")
    assert demande_de_reset("Réinitialise ta mémoire")
    assert not demande_de_reset("Quelle heure est-il ?")


class _Message(dict):
    """Imite le SubscriptableBaseModel d'ollama (accès par .get())."""

    def get(self, cle, defaut=None):
        return super().get(cle, defaut)


def _flux(*messages):
    """Imite le flux de ollama.chat(stream=True) : un chunk par message."""
    return iter([{"message": _Message(**m)} for m in messages])


def _appel_outil(nom="obtenir_meteo"):
    return {"function": {"name": nom, "arguments": {}}}


def test_ask_with_tools_sans_outil_ne_declenche_jamais_on_tool_call():
    """Une réponse purement conversationnelle (aucun tool_call) ne doit pas
    déclencher la phrase d'attente, même si des outils sont disponibles."""
    appels = []

    def fake_chat(model, messages, tools=None, stream=False, keep_alive=None):
        return _flux({"content": "Bon"}, {"content": "jour."})

    lm = _lm_factice()
    with patch("llm.ollama.chat", side_effect=fake_chat) as mock_chat:
        fragments = list(
            lm.ask_with_tools(
                "salut",
                tools=[{"x": 1}],
                tool_executor=lambda n, a: "r",
                on_tool_call=lambda: appels.append(1),
            )
        )

    assert fragments == ["Bon", "jour."]
    assert appels == []
    mock_chat.assert_called_once()  # pas de second appel redondant
    assert lm.history[-1] == {"role": "assistant", "content": "Bonjour."}


def test_ask_with_tools_diffuse_avant_la_fin_de_la_generation():
    """Le 1er fragment doit sortir avant que le LLM ait fini : c'est tout
    l'intérêt du streaming pour commencer à parler tôt."""
    produits = []

    def flux():
        for morceau in ("Un. ", "Deux."):
            produits.append(morceau)
            yield {"message": _Message(content=morceau)}

    lm = _lm_factice()
    with patch("llm.ollama.chat", return_value=flux()):
        reponse = lm.ask_with_tools("salut", tools=[{"x": 1}], tool_executor=lambda n, a: "r")
        assert next(reponse) == "Un. "

    assert produits == ["Un. "]


def test_ask_with_tools_avec_outil_declenche_on_tool_call_une_fois():
    appels = []
    flux_par_tour = iter(
        [
            _flux({"tool_calls": [_appel_outil()]}),
            _flux({"content": "Il fait beau."}),
        ]
    )

    lm = _lm_factice()
    with patch("llm.ollama.chat", side_effect=lambda **kw: next(flux_par_tour)):
        fragments = list(
            lm.ask_with_tools(
                "quel temps fait-il ?",
                tools=[{"x": 1}],
                tool_executor=lambda n, a: "ok",
                on_tool_call=lambda: appels.append(1),
            )
        )

    assert fragments == ["Il fait beau."]
    assert appels == [1]  # déclenché une seule fois, pas à chaque outil/tour


def test_ask_with_tools_renvoie_le_resultat_de_l_outil_au_llm():
    envoyes = []
    flux_par_tour = iter([_flux({"tool_calls": [_appel_outil()]}), _flux({"content": "Ok."})])

    def fake_chat(**kw):
        envoyes.append([dict(m) if isinstance(m, dict) else m for m in kw["messages"]])
        return next(flux_par_tour)

    lm = _lm_factice()
    with patch("llm.ollama.chat", side_effect=fake_chat):
        list(lm.ask_with_tools("meteo ?", tools=[{"x": 1}], tool_executor=lambda n, a: "Il pleut."))

    dernier = envoyes[1][-1]
    assert dernier == {"role": "tool", "tool_name": "obtenir_meteo", "content": "Il pleut."}


def test_ask_with_tools_sans_on_tool_call_ne_plante_pas():
    """on_tool_call est optionnel : son absence ne doit rien casser.
    max_rounds=1 fait sortir de la boucle sans réponse finale, ce qui
    déclenche l'appel de repli sans outil."""
    lm = _lm_factice()
    flux_par_tour = iter([_flux({"tool_calls": [_appel_outil()]}), _flux({"content": "Voilà."})])

    with patch("llm.ollama.chat", side_effect=lambda **kw: next(flux_par_tour)):
        fragments = list(
            lm.ask_with_tools(
                "quel temps fait-il ?",
                tools=[{"x": 1}],
                tool_executor=lambda n, a: "ok",
                max_rounds=1,
            )
        )

    assert fragments == ["Voilà."]


OUTIL_HEURE = {
    "type": "function",
    "function": {
        "name": "obtenir_date_heure",
        "parameters": {"type": "object", "properties": {"ville": {"type": "string"}}, "required": []},
    },
}
OUTIL_ALLUMER = {
    "type": "function",
    "function": {
        "name": "allumer",
        "parameters": {
            "type": "object",
            "properties": {"entity_id": {"type": "string"}},
            "required": ["entity_id"],
        },
    },
}


def _appels_du_llm(*appels):
    return _json_du_llm(appels=[{"outil": nom, "arguments": arguments} for nom, arguments in appels])


def _json_du_llm(**contenu):
    return {"message": _Message(content=json.dumps(contenu))}


def test_ask_tool_direct_relaie_le_resultat_sans_reformulation():
    """La phrase de l'outil est relayée telle quelle, en un seul appel au LLM,
    sans historique (il répondrait « de mémoire »), mais l'échange est mémorisé."""
    appels, attentes = [], []
    lm = _lm_factice()
    lm.history = [{"role": "user", "content": "vieille question"}, {"role": "assistant", "content": "vieille réponse"}]
    reponse_llm = _appels_du_llm(("obtenir_date_heure", {"ville": "Tokyo"}))

    def executeur(nom, arguments):
        appels.append((nom, arguments))
        return "Il est 8 heures 58."

    with patch("llm.ollama.chat", return_value=reponse_llm) as mock_chat:
        fragments = list(
            lm.ask_tool_direct("quelle heure à Tokyo ?", [OUTIL_HEURE], executeur, lambda: attentes.append(1))
        )

    assert fragments == ["Il est 8 heures 58."]
    assert appels == [("obtenir_date_heure", {"ville": "Tokyo"})]
    assert attentes == [1]
    mock_chat.assert_called_once()
    messages = mock_chat.call_args.kwargs["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[1]["content"] == "quelle heure à Tokyo ?"
    assert lm.history[-2:] == [
        {"role": "user", "content": "quelle heure à Tokyo ?"},
        {"role": "assistant", "content": "Il est 8 heures 58."},
    ]


def test_ask_tool_direct_reponse_illisible_appelle_l_outil_sans_argument():
    """JSON coupé ou vide : l'outil sans argument obligatoire répond quand même."""
    lm = _lm_factice()
    for contenu in ("", '{"appels": [{"out', "[]", '{"appels": []}', '{"appels": [{"outil": "inconnu", "arguments": {}}]}'):
        with patch("llm.ollama.chat", return_value={"message": _Message(content=contenu)}):
            assert list(lm.ask_tool_direct("on est quel jour ?", [OUTIL_HEURE], lambda n, a: f"{n} {a}")) == [
                "obtenir_date_heure {}"
            ], contenu


def test_ask_tool_direct_sans_parametre_n_appelle_pas_le_llm():
    """Aucun argument à extraire (ex: alertes météo) : un aller-retour LLM
    ne ferait que retarder la réponse."""
    lm = _lm_factice()
    outil = [{"type": "function", "function": {"name": "alerte", "parameters": {"type": "object", "properties": {}}}}]

    with patch("llm.ollama.chat") as mock_chat:
        fragments = list(lm.ask_tool_direct("y a-t-il une alerte ?", tools=outil, tool_executor=lambda n, a: "Aucune."))

    assert fragments == ["Aucune."]
    mock_chat.assert_not_called()
    assert lm.history[-1] == {"role": "assistant", "content": "Aucune."}


def _reponse_a_allume_la_lumiere(reponse_llm: dict) -> str:
    """Ce que Jarvis dit quand il manque l'argument obligatoire ; l'outil ne
    doit jamais être exécuté."""

    def executeur(nom, arguments):
        raise AssertionError("outil exécuté sans son argument obligatoire")

    lm = _lm_factice()
    with patch("llm.ollama.chat", return_value=reponse_llm):
        reponse = "".join(lm.ask_tool_direct("allume la lumière", [OUTIL_ALLUMER], executeur))
    assert lm.history[-1] == {"role": "assistant", "content": reponse}
    return reponse


def test_ask_tool_direct_relaie_la_question_du_llm():
    assert _reponse_a_allume_la_lumiere(_json_du_llm(question="Quelle lampe ?")) == "Quelle lampe ?"


def test_ask_tool_direct_demande_une_precision_si_l_argument_manque():
    for reponse_llm in (
        _appels_du_llm(("allumer", {})),
        _appels_du_llm(("allumer", {"entity_id": "light.salon"}), ("allumer", {"entity_id": ""})),
        _json_du_llm(question=""),
        {"message": _Message(content="C'est allumé.")},
    ):
        assert _reponse_a_allume_la_lumiere(reponse_llm) == DEMANDE_DE_PRECISION


def test_la_question_n_est_proposee_que_si_un_argument_est_obligatoire():
    """Sinon le LLM demanderait « dans quelle ville ? » au lieu de répondre."""
    assert "question" in json.dumps(_format_reponse([OUTIL_ALLUMER]))
    assert "question" not in json.dumps(_format_reponse([OUTIL_HEURE]))


def test_ask_tool_direct_execute_plusieurs_appels():
    """« Allume le salon et la cuisine »."""
    reponse_llm = _appels_du_llm(("allumer", {"entity_id": "light.salon"}), ("allumer", {"entity_id": "light.cuisine"}))
    with patch("llm.ollama.chat", return_value=reponse_llm):
        fragments = list(
            _lm_factice().ask_tool_direct(
                "allume le salon et la cuisine", [OUTIL_ALLUMER], lambda n, a: f"{a['entity_id']} : allumé."
            )
        )
    assert fragments == ["light.salon : allumé. light.cuisine : allumé."]


def test_ask_tool_direct_ignore_une_liste_ajoutee_apres_une_action():
    """Le LLM ajoute parfois « lister » pour vérifier : la réponse deviendrait une énumération."""
    lister = {"type": "function", "function": {"name": "lister", "parameters": OUTIL_HEURE["function"]["parameters"]}}
    reponse_llm = _appels_du_llm(("allumer", {"entity_id": "light.salon"}), ("lister", {}))
    with patch("llm.ollama.chat", return_value=reponse_llm):
        assert list(_lm_factice().ask_tool_direct("allume", [lister, OUTIL_ALLUMER], lambda n, a: n)) == ["allumer"]


def _allumer_apres_question(suite: str, reponse_llm: dict, attente_s: float = 0) -> tuple[str, dict]:
    """« Allume la lumière » -> « Quelle lampe ? » -> `suite`. Renvoie la
    réponse et les paramètres du dernier appel au LLM."""
    lm = _lm_factice()
    executeur = lambda nom, arguments: f"{arguments['entity_id']} : allumé."  # noqa: E731
    with (
        patch("llm.ollama.chat", side_effect=[_json_du_llm(question="Quelle lampe ?"), reponse_llm, _flux({"content": "Toc toc."})]) as chat,
        patch("llm.time.monotonic", side_effect=[0, attente_s, attente_s]),
    ):
        list(lm.ask_tool_direct("Allume la lumière", [OUTIL_ALLUMER], executeur))
        reponse = "".join(lm.ask_with_tools(suite, tools=[], tool_executor=lambda n, a: ""))
    return reponse, chat.call_args.kwargs


def test_la_reponse_a_une_question_complete_la_demande():
    """Sinon elle passe par le tool-calling libre, qui affirme sans agir."""
    reponse, appel = _allumer_apres_question("Celle du salon", _appels_du_llm(("allumer", {"entity_id": "light.salon"})))
    assert reponse == "light.salon : allumé."
    assert appel["messages"][-1]["content"] == "Allume la lumière. Celle du salon"


def test_changer_de_sujet_apres_une_question():
    """Même question une seconde fois : la phrase n'y répondait pas."""
    reponse, _ = _allumer_apres_question("Raconte une blague", _json_du_llm(question="Quelle lampe ?"))
    assert reponse == "Toc toc."


def test_une_question_ancienne_est_oubliee():
    reponse, _ = _allumer_apres_question("Raconte une blague", _flux({"content": "Toc toc."}), attente_s=3600)
    assert reponse == "Toc toc."


def test_ask_with_tools_dit_le_resultat_si_le_llm_reste_muet():
    flux = iter([_flux({"tool_calls": [_appel_outil()]}), _flux({"content": ""})])
    with patch("llm.ollama.chat", side_effect=lambda **kw: next(flux)):
        assert list(_lm_factice().ask_with_tools("météo ?", [{"x": 1}], lambda n, a: "Il pleut.")) == ["Il pleut."]


def _suite_directe(suite: str) -> str:
    """Ce que le LLM reçoit si `suite`, qui nomme elle-même l'outil, suit « Lequel ? »."""
    lm = _lm_factice()
    with patch("llm.ollama.chat", return_value=_appels_du_llm(("allumer", {"entity_id": "x"}))) as chat:
        list(lm.ask_tool_direct("Annule mon réveil", [OUTIL_ALLUMER], lambda n, a: "Lequel ?"))
        list(lm.ask_tool_direct(suite, [OUTIL_ALLUMER], lambda n, a: "Fait."))
    return chat.call_args_list[1].kwargs["messages"][-1]["content"]


def test_une_reponse_qui_nomme_l_outil_complete_aussi_la_demande():
    """Seule, « Le réveil de 7 heures » en programmait un au lieu de le supprimer."""
    assert _suite_directe("Le réveil de 7 heures") == "Annule mon réveil. Le réveil de 7 heures"
    assert _suite_directe("Réveille-moi à 9 heures") == "Réveille-moi à 9 heures"
