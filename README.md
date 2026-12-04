# Plume

Plume turns a day at home into a spoken adventure for a child. Home Assistant makes the Google
speakers talk at set times, and a phone page shows big picture buttons so the child can answer.
Each answer picks what Plume says next.

- **Player** (on the parent's phone): http://192.168.1.28:8097/jouer
- **Editor** (steps, times, sentences, answers, speaker and voice per step): http://192.168.1.28:8097/editer

## How a story works
- A step with a time starts by itself at that time. Other steps follow an answer or the previous step.
- A step without answers moves on after its sentence plus a wait (for example a 30 min video game timer).
- Placeholders in sentences: `{prenom}`, `{heure}`, `{programme}`, `{etoiles}`.
- Voices: Microsoft Edge voices through the `edge_tts` custom integration in Home Assistant
  (entity `tts.edge_tts_service_edge_tts`), or Google Translate when no voice is set.
- Start screen: "Commencer la journée" waits for the next step, "Reprendre" catches up,
  "Lancer pour demain matin" arms the next day. "Simulation" plays the story by hand.

## Files
- `app/engine.py`: the story engine (timed steps, answers, speaking through Home Assistant).
- `app/main.py`: the API. `app/static/`: the player and editor pages.
- `app/story.default.json`: an empty story, copied on the first start. You build your own in the editor.
- `tests/example_story.json`: a full example day used by the tests (and a good model to copy).
- `stories/`: your own saved stories, kept out of git (they hold the child's name).
- The live story is `data/story.json` on the NAS (not in git).

## Run
- Deploy: `./deploy.sh` (copies to `/volume1/docker/journee-aventure` and rebuilds; keeps `.env` and `data/`).
- Secrets: `HA_TOKEN` (a dedicated long-lived Home Assistant token) in `.env` on the NAS, set with
  `read -rsp 'Token: ' T; echo; printf %s "$T" | ssh nas /volume1/docker/journee-aventure/set-secret.sh HA_TOKEN; unset T`
- Tests: `ssh nas "/usr/local/bin/docker exec journee-aventure python -m pytest -q"`
