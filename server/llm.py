"""Module LLM utilisant Ollama comme serveur d'inférence local."""
import json
import re
import time
from typing import Callable, Iterator

import ollama

import config
from trigger import contient_une_phrase


# Dite quand un argument obligatoire manque et que le LLM n'a pas posé de question.
DEMANDE_DE_PRECISION = "Je n'ai pas bien compris. Peux-tu préciser ta demande ?"

QUESTION_OUVERTE_S = 60  # au-delà, la phrase suivante est une nouvelle demande

# « Le réveil de 7 heures », « celui du salon » : une réponse, pas une nouvelle demande.
_SANS_VERBE = re.compile(r"\W*(?:(?:celui|celle|ceux|celles|le|la|les|mon|ma|mes)\b|l['’])", re.IGNORECASE)

CONSIGNE_JSON = (
    'Réponds uniquement par un objet JSON : {"appels": [{"outil": ..., "arguments": {...}}]} '
    "pour appeler l'outil qui répond à la demande, une fois par appareil ou action "
    "demandés. S'il manque une information indispensable, ou si plusieurs appareils "
    'peuvent convenir sans savoir lequel : {"question": "..."}, une courte question à '
    "l'utilisateur, en le tutoyant. Outils :\n"
)


def _arguments_obligatoires(tools: list[dict], nom: str) -> list[str]:
    for outil in tools:
        fonction = outil.get("function", {})
        if fonction.get("name") == nom:
            return fonction.get("parameters", {}).get("required", [])
    return []


def _format_reponse(tools: list[dict]) -> dict:
    """Schéma JSON imposé au LLM par Ollama : un ou plusieurs appels aux
    `tools`, ou une question si un argument obligatoire peut manquer."""
    appels = [
        {
            "type": "object",
            "properties": {
                "outil": {"const": outil["function"]["name"]},
                "arguments": {**outil["function"]["parameters"], "additionalProperties": False},
            },
            "required": ["outil", "arguments"],
        }
        for outil in tools
    ]
    choix = [
        {
            "type": "object",
            "properties": {"appels": {"type": "array", "items": {"anyOf": appels}, "minItems": 1}},
            "required": ["appels"],
        }
    ]
    if any(outil["function"]["parameters"].get("required") for outil in tools):
        choix.append(
            {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}
        )
    return {"anyOf": choix}


def demande_de_reset(texte: str) -> bool:
    """Détecte si une phrase transcrite demande de réinitialiser l'historique
    de conversation en cours (ex: "oublie tout")."""
    return contient_une_phrase(texte, config.MEMORY_RESET_PHRASES)


class LanguageModel:
    def __init__(
        self,
        system_prompt: str,
        model: str = config.LLM_MODEL,
    ):
        self.model = model
        # Le system prompt n'est jamais persisté : il est reconstruit à
        # chaque lancement (ex: liste à jour des appareils Home Assistant).
        self._system_message = {"role": "system", "content": system_prompt}

        # Historique de conversation, gardé en mémoire pour la durée de la
        # session uniquement (voir oublier_tout) — pas de persistance sur
        # disque : à chaque lancement, Jarvis repart sans historique.
        self.history: list[dict] = []

        # (demande, outils, exécuteur, question posée, instant) si Jarvis vient
        # de demander une précision, voir _completer_la_demande.
        self._question_ouverte: tuple | None = None

    def _messages_completes(self, question: str) -> list[dict]:
        return [self._system_message] + self.history + [{"role": "user", "content": question}]

    def _tronquer_historique(self) -> None:
        """Ne garde que les N derniers échanges (config.CONVERSATION_MAX_ECHANGES),
        pour ne pas faire grossir indéfiniment le contexte envoyé au LLM à
        chaque tour (latence + risque de saturer sa fenêtre de contexte)."""
        max_messages = config.CONVERSATION_MAX_ECHANGES * 2  # 2 messages par échange
        if len(self.history) > max_messages:
            self.history = self.history[-max_messages:]

    def _enregistrer_echange(self, question: str, reponse: str) -> None:
        self.history.append({"role": "user", "content": question})
        self.history.append({"role": "assistant", "content": reponse})
        self._tronquer_historique()

    def ask_with_tools(
        self,
        question: str,
        tools: list[dict],
        tool_executor: Callable[[str, dict], str],
        max_rounds: int = 3,
        on_tool_call: Callable[[], None] | None = None,
    ) -> Iterator[str]:
        """Diffuse la réponse du LLM morceau par morceau, en le laissant
        appeler des outils avant de répondre : la synthèse vocale peut
        commencer avant la fin de la génération.

        Les appels d'outils (et leurs résultats) restent locaux à cet appel :
        seules la question et la réponse finale sont gardées dans l'historique.

        `on_tool_call`, si fourni, est appelé une seule fois, dès qu'un outil
        va être exécuté — pour une phrase d'attente ("Je vérifie ça...").
        Jamais appelé pour une réponse purement conversationnelle.

        Pour un outil dont le résultat est déjà une phrase prête à être dite,
        voir `ask_tool_direct` : plus fiable et plus rapide."""
        suite = self._completer_la_demande(question, on_tool_call)
        if suite is not None:
            yield suite
            return

        messages = self._messages_completes(question)
        accuse_donne = False
        resultats: list[str] = []

        for _ in range(max_rounds):
            fragments: list[str] = []
            tool_calls: list = []
            for chunk in ollama.chat(
                model=self.model, messages=messages, tools=tools, stream=True,
                keep_alive=config.LLM_KEEP_ALIVE,
            ):
                message = chunk["message"]
                delta = message.get("content")
                if delta:
                    fragments.append(delta)
                    yield delta
                tool_calls.extend(message.get("tool_calls") or [])

            if not tool_calls:
                if not "".join(fragments).strip():  # muet, souvent après un outil
                    fragments = [" ".join(resultats) or DEMANDE_DE_PRECISION]
                    yield fragments[0]
                self._enregistrer_echange(question, "".join(fragments))
                return

            if not accuse_donne and on_tool_call is not None:
                accuse_donne = True
                on_tool_call()

            messages.append(
                {"role": "assistant", "content": "".join(fragments), "tool_calls": tool_calls}
            )
            for call in tool_calls:
                nom = call["function"]["name"]
                resultats.append(str(tool_executor(nom, call["function"]["arguments"])))
                messages.append({"role": "tool", "tool_name": nom, "content": resultats[-1]})

        # max_rounds atteint sans réponse finale (le LLM n'a fait qu'appeler
        # des outils) : on lui redemande une conclusion, sans nouvel outil.
        fragments = []
        for chunk in ollama.chat(
            model=self.model, messages=messages, stream=True, keep_alive=config.LLM_KEEP_ALIVE
        ):
            delta = chunk["message"]["content"]
            if delta:
                fragments.append(delta)
                yield delta

        self._enregistrer_echange(question, "".join(fragments))

    def ask_tool_direct(
        self,
        question: str,
        tools: list[dict],
        tool_executor: Callable[[str, dict], str],
        on_tool_call: Callable[[], None] | None = None,
    ) -> Iterator[str]:
        """Comme ask_with_tools, mais pour un outil dont le résultat est
        déjà une phrase prête à être dite (météo, date/heure, minuteur...) :
        on s'arrête après l'appel d'outil, sans redemander au LLM de la
        reformuler. Sinon un petit modèle invente parfois un gabarit non rempli
        ("[jour], [mois]") ou bascule en anglais.

        Le LLM ne sert qu'à choisir l'outil et ses arguments (et n'est même pas
        appelé pour un outil sans paramètre), dans un format JSON imposé : avec
        le tool-calling libre, qwen3.5:9b dit souvent « c'est fait » sans
        appeler l'outil. Réponse illisible : le premier outil de `tools` est
        appelé sans argument. S'il manque un argument obligatoire, rien n'est
        exécuté : on relaie la question du LLM, ou DEMANDE_DE_PRECISION.

        Jamais d'historique envoyé au modèle : sur une question de suivi,
        un petit modèle répond "de mémoire" au lieu de rappeler l'outil (valeur
        périmée, ou confirmation d'action jamais exécutée). Le tour reste
        mémorisé pour la suite (voir _enregistrer_echange)."""
        if self._question_ouverte and self._question_ouverte[1] == tools and _SANS_VERBE.match(question):
            suite = self._completer_la_demande(question, on_tool_call)
            if suite is not None:
                yield suite
                return

        reponse = self._executer_direct(question, tools, tool_executor, on_tool_call)
        self._clore_direct(question, question, tools, tool_executor, reponse)
        yield reponse

    def _completer_la_demande(self, question: str, on_tool_call: Callable[[], None] | None) -> str | None:
        """Réponse à la question que Jarvis vient de poser (« Allume la
        lumière » - « Quelle lampe ? » - « Celle du salon ») : on rejoue la
        demande complétée. None s'il n'y en a pas, ou si la même question
        revient (l'utilisateur a changé de sujet)."""
        ouverte, self._question_ouverte = self._question_ouverte, None
        if ouverte is None:
            return None
        demande, tools, tool_executor, question_posee, instant = ouverte
        if time.monotonic() - instant > QUESTION_OUVERTE_S:
            return None
        complete = f"{demande.rstrip(' .')}. {question}"
        reponse = self._executer_direct(complete, tools, tool_executor, on_tool_call)
        if reponse == question_posee:
            return None
        self._clore_direct(question, complete, tools, tool_executor, reponse)
        return reponse

    def _clore_direct(self, question: str, demande: str, tools, tool_executor, reponse: str) -> None:
        self._question_ouverte = (
            (demande, tools, tool_executor, reponse, time.monotonic()) if reponse.endswith("?") else None
        )
        self._enregistrer_echange(question, reponse)

    def _executer_direct(
        self,
        question: str,
        tools: list[dict],
        tool_executor: Callable[[str, dict], str],
        on_tool_call: Callable[[], None] | None,
    ) -> str:
        sans_parametre = not tools[0]["function"]["parameters"]["properties"]
        choix = {} if sans_parametre else self._choisir_outil(question, tools)
        noms = [outil["function"]["name"] for outil in tools]
        appels = [
            (appel["outil"], appel.get("arguments") or {})
            for appel in choix.get("appels", [])
            if appel.get("outil") in noms
        ] or [(noms[0], {})]
        # Le premier outil consulte sans rien changer : inutile après une action.
        appels = [appel for appel in appels if appel[0] != noms[0]] or appels

        if "question" in choix or any(
            arguments.get(cle) in (None, "")
            for nom, arguments in appels
            for cle in _arguments_obligatoires(tools, nom)
        ):
            return choix.get("question") or DEMANDE_DE_PRECISION
        if on_tool_call is not None:
            on_tool_call()
        return " ".join(str(tool_executor(nom, arguments)) for nom, arguments in appels)

    def _choisir_outil(self, question: str, tools: list[dict]) -> dict:
        """{"appels": [...]} ou {"question": ...} ; {} si la réponse est illisible."""
        consigne = CONSIGNE_JSON + json.dumps([outil["function"] for outil in tools], ensure_ascii=False)
        reponse = ollama.chat(
            model=self.model,
            messages=[
                {"role": "system", "content": f"{self._system_message['content']}\n\n{consigne}"},
                {"role": "user", "content": question},
            ],
            format=_format_reponse(tools),
            think=False,  # le format suffit ; réfléchir triplerait l'attente
            options={"temperature": 0},
            keep_alive=config.LLM_KEEP_ALIVE,
        )
        try:
            choix = json.loads(reponse["message"].get("content") or "")
        except ValueError:
            return {}
        return choix if isinstance(choix, dict) else {}

    def warm_up(self) -> None:
        """Charge le modèle en VRAM (sans rien générer) : la première question
        ne paie pas le chargement. Lève une exception si Ollama est
        indisponible."""
        ollama.generate(model=self.model, prompt="", keep_alive=config.LLM_KEEP_ALIVE)

    def oublier_tout(self) -> Iterator[str]:
        """Efface l'historique de cette session et le confirme. Un flux, comme
        les autres réponses : l'effacement a lieu à sa lecture, donc sous le
        verrou de conversation (voir main.sous_verrou)."""
        self.history = []
        self._question_ouverte = None
        yield config.MEMORY_RESET_CONFIRMATION
