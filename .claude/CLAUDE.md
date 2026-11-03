# Jarvis (assistant-vocal-local) : consignes pour Claude

Lire d'abord `../methode/METHODE.md`, à chaque reprise. Ce fichier ne contient que les divergences et ce qui est propre
au projet.

Type : assistant vocal (aucun fichier de type). Statut : POC.

Assistant vocal en français : mot-clé, STT, LLM (Ollama), TTS, domotique Home Assistant. Installation : `README.md`.
Fonctionnement de chaque module : `ARCHITECTURE.md`.

- Tests : `pytest tests/` (serveur) ; `satellite/tests/` pour le client.
- **100 % local** : aucun service cloud. Seule exception, le Home Assistant du réseau de la maison.
- Le moins de dépendances possible. Pas de recherche web générale : un besoin précis donne un petit module dédié,
  comme `weather.py`.
- `config.yml` est ignoré par Git : l'exemple à tenir à jour est `config.yml.example`.
