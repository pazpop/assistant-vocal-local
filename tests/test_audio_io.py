"""Tests pour audio_io.py : une annonce ne se joue pas pendant l'écoute (sans son)."""
import threading
from unittest.mock import patch

import numpy as np

import audio_io


def test_une_annonce_attend_la_fin_de_l_ecoute():
    """Sinon le micro prend « Rappel : ... » pour une question."""
    son = np.ones(4, dtype=np.float32)
    with patch("audio_io.sd") as sd:
        with audio_io.verrou_lecture:  # Jarvis écoute
            annonce = threading.Thread(target=audio_io.play_audio, args=(son, 16000))
            annonce.start()
            annonce.join(timeout=0.2)
            sd.play.assert_not_called()

            audio_io.play_audio(son, 16000)  # la salutation, elle, passe
            assert sd.play.call_count == 1
        annonce.join(timeout=5)
        assert sd.play.call_count == 2
