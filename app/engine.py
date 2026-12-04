"""Story engine: which step is on, timed steps, answers, and speaking through Home Assistant.

A story is a list of steps. A step with a time ("at": "HH:MM") starts by itself at that time.
Other steps are reached through "next" (after the step is spoken) or through a choice's "next".
"""
import asyncio
import copy
import datetime as dt
import json
import logging
import os
import re
import time
import unicodedata
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger("aventure")

TZ = ZoneInfo(os.getenv("TZ_NAME", "Europe/Paris"))
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
DEFAULT_STORY = Path(__file__).parent / "story.default.json"
HA_URL = os.getenv("HA_URL", "http://192.168.1.28:8123").rstrip("/")
HA_TOKEN = os.getenv("HA_TOKEN", "")
OUTPUTS = ("google", "phone", "both")
EDGE_TTS_ENTITY = os.getenv("EDGE_TTS_ENTITY", "tts.edge_tts_service_edge_tts")
ID_RE = re.compile(r"^[a-z0-9_-]{1,40}$")


def minutes(hm: str) -> int:
    h, m = hm.split(":")
    return int(h) * 60 + int(m)


def hm_to_speech(hm: str) -> str:
    h, m = (int(x) for x in hm.split(":"))
    if h == 12 and m == 0:
        return "midi"
    if h == 0 and m == 0:
        return "minuit"
    word = "heure" if h == 1 else "heures"
    return f"{h} {word}" + (f" {m}" if m else "")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")


def validate_story(story: dict) -> list[str]:
    """Return a list of problems (empty when the story is fine)."""
    errors = []
    steps = story.get("steps")
    if not isinstance(steps, list) or not steps:
        return ["The story needs at least one step."]
    ids = [s.get("id", "") for s in steps]
    for i, sid in enumerate(ids):
        if not ID_RE.match(sid or ""):
            errors.append(f"Step {i + 1}: id « {sid} » must be lowercase letters, digits, - or _.")
    dupes = {x for x in ids if ids.count(x) > 1}
    if dupes:
        errors.append("Duplicate ids: " + ", ".join(sorted(dupes)))
    known = set(ids)
    for s in steps:
        at = s.get("at") or ""
        if at and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", at):
            errors.append(f"{s.get('id')}: time « {at} » must be HH:MM.")
        refs = [s.get("next")] + [c.get("next") for c in s.get("choices") or []]
        for r in refs:
            if r and r not in known:
                errors.append(f"{s.get('id')}: next step « {r} » does not exist.")
        if not (s.get("say") or "").strip():
            errors.append(f"{s.get('id')}: the sentence to say is empty.")
    return errors


class Engine:
    def __init__(self, data_dir: Path = DATA_DIR, speak_google=None, clock=None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.story_path = self.data_dir / "story.json"
        self.state_path = self.data_dir / "state.json"
        if not self.story_path.exists():
            self.story_path.write_text(DEFAULT_STORY.read_text(encoding="utf-8"), encoding="utf-8")
        self.story = json.loads(self.story_path.read_text(encoding="utf-8"))
        vol = self.story.get("volume")
        if isinstance(vol, float) and vol < 1:  # old 0-1 scale -> speaker scale 0-10
            self.story["volume"] = round(vol * 10)
        self.state = self._load_state()
        self._speak_google = speak_google or self._ha_speak
        self._clock = clock or (lambda: dt.datetime.now(TZ))
        self.lock = asyncio.Lock()

    # ---------- persistence
    def _blank_state(self) -> dict:
        return {"running": False, "sim": False, "sim_clock": None, "step": None, "text": "",
                "seq": 0, "stars": 0, "fired": [], "auto": None, "output": "both",
                "log": [], "last_error": None, "day": None}

    def _load_state(self) -> dict:
        state = self._blank_state()
        if self.state_path.exists():
            try:
                state.update(json.loads(self.state_path.read_text(encoding="utf-8")))
            except ValueError:
                log.warning("state.json unreadable, starting blank")
        return state

    def _save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.state_path)

    def save_story(self, story: dict) -> list[str]:
        errors = validate_story(story)
        if errors:
            return errors
        self.story = story
        tmp = self.story_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(story, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.story_path)
        return []

    # ---------- helpers
    def step(self, sid):
        return next((s for s in self.story["steps"] if s["id"] == sid), None)

    def timed_steps(self):
        return sorted((s for s in self.story["steps"] if s.get("at")), key=lambda s: minutes(s["at"]))

    def now_hm(self) -> str:
        if self.state["running"] and self.state["sim"] and self.state["sim_clock"]:
            return self.state["sim_clock"]
        return self._clock().strftime("%H:%M")

    def next_timed(self):
        return next((s for s in self.timed_steps() if s["id"] not in self.state["fired"]), None)

    def programme(self) -> str:
        now = minutes(self.now_hm())
        parts = [f"à {hm_to_speech(s['at'])}, {s.get('title') or s['id']}"
                 for s in self.timed_steps()
                 if s["id"] not in self.state["fired"] and minutes(s["at"]) >= now]
        if not parts:
            return "la journée est presque finie"
        if len(parts) == 1:
            return parts[0]
        return ", ".join(parts[:-1]) + ", et enfin " + parts[-1]

    def render(self, text: str) -> str:
        values = {
            "prenom": self.story.get("child_name") or "champion",
            "etoiles": str(self.state["stars"]),
            "heure": hm_to_speech(self.now_hm()),
            "programme": self.programme(),
        }
        return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), text)

    def _log(self, kind: str, detail: str):
        self.state["log"].append({"t": self._clock().strftime("%H:%M:%S"), "clock": self.now_hm(),
                                  "kind": kind, "detail": detail})
        self.state["log"] = self.state["log"][-200:]

    # ---------- speaking
    async def _ha_speak(self, speaker: str, text: str, volume, voice: str | None = None, rate: str | None = None):
        if not HA_TOKEN:
            raise RuntimeError("HA_TOKEN not set: Google speakers cannot talk (phone voice still works)")
        headers = {"Authorization": f"Bearer {HA_TOKEN}"}
        async with httpx.AsyncClient(timeout=15) as client:
            if volume is not None:
                r = await client.post(f"{HA_URL}/api/services/media_player/volume_set", headers=headers,
                                      json={"entity_id": speaker,
                                            "volume_level": max(0, min(10, float(volume))) / 10})
                r.raise_for_status()
            if voice:  # Microsoft Edge voice (custom integration edge_tts)
                options = {"voice": voice}
                if rate:
                    options["rate"] = rate
                r = await client.post(f"{HA_URL}/api/services/tts/speak", headers=headers,
                                      json={"entity_id": EDGE_TTS_ENTITY, "media_player_entity_id": speaker,
                                            "message": text, "options": options})
            else:
                r = await client.post(f"{HA_URL}/api/services/tts/google_translate_say", headers=headers,
                                      json={"entity_id": speaker, "message": text, "language": "fr"})
            r.raise_for_status()

    def _speak(self, text: str, step: dict | None = None):
        """Set the text the phone reads (seq bump) and send it to the Google speaker if enabled."""
        self.state["text"] = text
        self.state["seq"] += 1
        if self.state["output"] in ("google", "both") and text.strip():
            step = step or {}
            speaker = step.get("speaker") or self.story.get("speaker")
            voice = step.get("voice") or self.story.get("voice") or None
            asyncio.get_running_loop().create_task(
                self._google_task(speaker, text, self.story.get("volume"), voice, self.story.get("rate") or None))

    async def _google_task(self, speaker, text, volume, voice=None, rate=None):
        try:
            await self._speak_google(speaker, text, volume, voice, rate)
            self.state["last_error"] = None
        except Exception as exc:  # noqa: BLE001 - shown to the user in the page
            self.state["last_error"] = f"Google speaker: {exc}"
            log.warning("speak failed: %s", exc)

    # ---------- moves
    def goto(self, sid, prefix: str = ""):
        step = self.step(sid) if sid else None
        self.state["auto"] = None
        if step is None:
            self.state["step"] = None
            if prefix.strip():
                self._speak(self.render(prefix))
            self._log("idle", prefix.strip())
            self._save()
            return
        self.state["step"] = sid
        self.state["stars"] += int(step.get("stars") or 0)
        text = self.render((prefix + " " + step["say"]).strip())
        self._speak(text, step)
        self._log("step", sid)
        if not step.get("choices") and step.get("next"):
            wait = float(step.get("wait") if step.get("wait") not in (None, "") else 5)
            self.state["auto"] = {"next": step["next"], "at": time.time() + wait + len(text) / 13}
        self._save()

    def start_options(self) -> dict:
        """What the start screen should offer at this moment (real day)."""
        timed = self.timed_steps()
        now = minutes(self._clock().strftime("%H:%M"))
        past = [s for s in timed if minutes(s["at"]) < now]  # this minute's step still plays
        if timed and len(past) == len(timed):
            return {"mode": "tomorrow", "first_at": timed[0]["at"]}
        nxt = next((s for s in timed if minutes(s["at"]) >= now), None)
        return {"mode": "today", "first_at": nxt["at"] if nxt else None,
                "last_past": {"id": past[-1]["id"], "at": past[-1]["at"], "title": past[-1].get("title")} if past else None}

    def start(self, sim: bool, catch_up: bool = False, tomorrow: bool = False):
        if not self.story.get("steps"):
            return  # nothing to play yet: the story is created in the editor
        output = self.state.get("output", "both")
        self.state = self._blank_state()
        self.state.update(running=True, sim=sim, output=output, day=self._clock().date().isoformat())
        timed = self.timed_steps()
        if sim:
            first = timed[0] if timed else self.story["steps"][0]
            self.state["sim_clock"] = first.get("at") or "08:00"
            if first.get("at"):
                self.state["fired"].append(first["id"])
            self._log("start", "simulation")
            self.goto(first["id"])
            return
        now = minutes(self.now_hm())
        past = [s for s in timed if minutes(s["at"]) < now]  # this minute's step still plays
        if tomorrow or (timed and len(past) == len(timed)):
            # Asked for tomorrow, or started after the last step (e.g. the evening before): the day begins tomorrow.
            self.state["day"] = (self._clock().date() + dt.timedelta(days=1)).isoformat()
            self._log("start", "real day, tomorrow")
            self.goto(None)
            return
        self.state["fired"] = [s["id"] for s in past]
        self._log("start", "real day" + (", catch up" if catch_up else ""))
        if catch_up and past:
            self.goto(past[-1]["id"])
        elif not timed:
            self.goto(self.story["steps"][0]["id"])
        else:
            self.goto(None)  # wait quietly for the next timed step

    def stop(self):
        self.state["running"] = False
        self.state["auto"] = None
        self._log("stop", "")
        self._save()

    def answer(self, index: int, seq: int | None = None) -> bool:
        if seq is not None and seq != self.state["seq"]:
            return False  # stale tap (double tap or an older screen)
        step = self.step(self.state["step"])
        if not step or not (0 <= index < len(step.get("choices") or [])):
            return False
        choice = step["choices"][index]
        self.state["stars"] += int(choice.get("stars") or 0)
        self._log("answer", f"{step['id']} → {choice.get('label')}")
        nxt = choice.get("next") or step.get("next")
        self.goto(nxt, prefix=choice.get("say") or "")
        return True

    def skip_to_next_time(self):
        """Simulation: move the clock to the next timed step and start it. Real day: start it now."""
        nxt = self.next_timed()
        if not nxt:
            return False
        if self.state["sim"]:
            self.state["sim_clock"] = nxt["at"]
        self.state["fired"].append(nxt["id"])
        self.goto(nxt["id"])
        return True

    def skip_auto(self) -> bool:
        """Move on now instead of waiting for the timer (e.g. the 30 min of video games)."""
        auto = self.state.get("auto")
        if not auto:
            return False
        self.goto(auto["next"])
        return True

    def repeat(self):
        if self.state["text"]:
            step = self.step(self.state["step"])
            self._speak(self.state["text"], step)
            self._save()

    def set_output(self, output: str):
        if output in OUTPUTS:
            self.state["output"] = output
            self._save()

    # ---------- clock
    def tick(self):
        if not self.state["running"]:
            return
        auto = self.state.get("auto")
        if auto and time.time() >= auto["at"]:
            self.goto(auto["next"])
            return
        if self.state["sim"]:
            return
        today = self._clock().date().isoformat()
        day = self.state.get("day") or today
        if day > today:  # armed for tomorrow: nothing happens today
            return
        if day < today:  # a day has passed: don't replay yesterday's leftovers
            self.stop()
            return
        now = minutes(self.now_hm())
        due = [s for s in self.timed_steps() if s["id"] not in self.state["fired"] and minutes(s["at"]) <= now]
        if due:
            self.state["fired"].extend(s["id"] for s in due)
            self.goto(due[-1]["id"])

    async def run(self):
        while True:
            try:
                async with self.lock:
                    self.tick()
            except Exception:  # noqa: BLE001 - keep the clock alive
                log.exception("tick failed")
            await asyncio.sleep(2)

    # ---------- view
    def view(self) -> dict:
        state = copy.deepcopy(self.state)
        state.pop("log")
        step = self.step(state["step"])
        nxt = self.next_timed()
        return {
            **state,
            "clock": self.now_hm(),
            "current": step,
            "next_timed": {"id": nxt["id"], "at": nxt["at"], "title": nxt.get("title"),
                           "emoji": nxt.get("emoji")} if nxt else None,
            "auto_in": max(0, round(state["auto"]["at"] - time.time())) if state.get("auto") else None,
            "title": self.story.get("title"),
            "child_name": self.story.get("child_name"),
            "google_ready": bool(HA_TOKEN),
            "has_story": bool(self.story.get("steps")),
            "tomorrow": bool(state.get("day")) and state["day"] > self._clock().date().isoformat() and not state["sim"],
            "start_options": self.start_options(),
            "log": self.state["log"][-15:],
        }
