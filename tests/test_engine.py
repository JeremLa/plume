import asyncio
import datetime as dt

import pytest

from pathlib import Path

from app import engine as eng

PARIS = eng.TZ
EXAMPLE = Path(__file__).parent / "example_story.json"


def make(tmp_path, hm="08:00"):
    spoken = []

    async def fake(speaker, text, volume, voice=None, rate=None):
        spoken.append((speaker, text, voice))

    now = {"t": dt.datetime(2026, 12, 1, *map(int, hm.split(":")), tzinfo=PARIS)}
    (tmp_path / "story.json").write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    e = eng.Engine(tmp_path, speak_google=fake, clock=lambda: now["t"])
    return e, spoken, now


def run(coro_fn):
    async def main():
        coro_fn()
        await asyncio.sleep(0)
    asyncio.run(main())


def test_example_story_is_valid(tmp_path):
    e, _, _ = make(tmp_path)
    assert eng.validate_story(e.story) == []


def test_fresh_install_starts_empty(tmp_path):
    e = eng.Engine(tmp_path)
    assert e.story["steps"] == []
    run(lambda: e.start(sim=True))
    run(lambda: e.start(sim=False))
    assert not e.state["running"]
    assert e.view()["current"] is None and e.view()["next_timed"] is None


def test_real_day_flow(tmp_path):
    e, spoken, now = make(tmp_path, "08:00")

    def flow():
        e.start(sim=False)
        assert e.state["step"] is None            # 08:00 step plays on the next tick
        e.tick()
        assert e.state["step"] == "reveil"
        e.answer(0, e.state["seq"])               # "Oui, super !"
        assert e.state["step"] == "petit-dej"
        assert e.state["text"].startswith("Génial")
        e.answer(0, e.state["seq"])               # programme
        assert "à 9 heures, la mission brosse à dents" in e.state["text"]
        assert e.state["stars"] == 1
        assert not e.answer(0, e.state["seq"] - 1)  # stale tap ignored
        now["t"] = now["t"].replace(hour=9, minute=0)
        e.tick()
        assert e.state["step"] == "habillage"
    run(flow)


def test_start_mid_day_waits_unless_catch_up(tmp_path):
    e, spoken, _ = make(tmp_path, "11:20")
    run(lambda: e.start(sim=False))
    assert e.state["step"] is None and spoken == []      # nothing said, waits for 12:00
    assert e.next_timed()["id"] == "repas"
    run(lambda: e.start(sim=False, catch_up=True))
    assert e.state["step"] == "devinette-1"
    assert "reveil" in e.state["fired"]


def test_start_in_the_evening_arms_tomorrow(tmp_path):
    e, spoken, now = make(tmp_path, "22:00")
    assert e.start_options()["mode"] == "tomorrow"
    run(lambda: e.start(sim=False))
    assert e.state["fired"] == [] and e.state["day"] == "2026-12-02"
    e.tick()
    assert e.state["step"] is None and e.state["running"]
    now["t"] = dt.datetime(2026, 12, 2, 8, 0, tzinfo=PARIS)
    run(e.tick)
    assert e.state["step"] == "reveil"


def test_stale_run_stops_next_day(tmp_path):
    e, _, now = make(tmp_path, "09:30")
    run(lambda: e.start(sim=False))
    now["t"] = dt.datetime(2026, 12, 2, 8, 0, tzinfo=PARIS)
    e.tick()
    assert not e.state["running"]


def test_simulation_skips_clock(tmp_path):
    e, _, _ = make(tmp_path, "22:00")

    def flow():
        e.start(sim=True)
        assert e.state["step"] == "reveil" and e.now_hm() == "08:00"
        e.skip_to_next_time()
        assert e.state["step"] == "habillage" and e.now_hm() == "09:00"
        e.tick()                                   # sim: real clock never fires steps
        assert e.state["step"] == "habillage"
    run(flow)


def test_wrong_riddle_retries(tmp_path):
    e, _, _ = make(tmp_path, "11:16")

    def flow():
        e.start(sim=False, catch_up=True)
        e.answer(1, e.state["seq"])                # carotte
        assert e.state["step"] == "devinette-1"
        assert "Essaie encore" in e.state["text"]
    run(flow)


def test_validation_catches_bad_links(tmp_path):
    e, _, _ = make(tmp_path)
    story = {"steps": [{"id": "a", "say": "x", "next": "zz", "at": "25:00"}]}
    errs = eng.validate_story(story)
    assert any("zz" in x for x in errs) and any("25:00" in x for x in errs)


def test_hour_speech():
    assert eng.hm_to_speech("12:00") == "midi"
    assert eng.hm_to_speech("10:30") == "10 heures 30"
    assert eng.hm_to_speech("01:00") == "1 heure"


def test_volume_is_speaker_scale(tmp_path):
    (tmp_path / "story.json").write_text('{"volume": 0.5, "steps": [{"id": "a", "say": "x"}]}')
    calls = []

    class FakeResp:
        def raise_for_status(self): pass

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def post(self, url, headers, json):
            calls.append(json)
            return FakeResp()

    e = eng.Engine(tmp_path)
    assert e.story["volume"] == 5
    eng.HA_TOKEN, old = "x", eng.HA_TOKEN
    eng.httpx.AsyncClient, old_client = FakeClient, eng.httpx.AsyncClient
    try:
        asyncio.run(e._ha_speak("media_player.x", "hi", 7))
    finally:
        eng.HA_TOKEN, eng.httpx.AsyncClient = old, old_client
    assert calls[0]["volume_level"] == 0.7


def test_step_voice_overrides_story_voice(tmp_path):
    e, spoken, _ = make(tmp_path, "08:00")
    e.story["voice"] = "fr-FR-HenriNeural"
    e.story["steps"][1]["voice"] = "fr-FR-EloiseNeural"   # petit-dej

    async def main():
        e.start(sim=False)
        e.tick()
        await asyncio.sleep(0)
        e.answer(0, e.state["seq"])
        await asyncio.sleep(0)
    asyncio.run(main())
    assert spoken[0][2] == "fr-FR-HenriNeural" and spoken[1][2] == "fr-FR-EloiseNeural"


def test_tomorrow_button_in_the_afternoon(tmp_path):
    e, spoken, now = make(tmp_path, "15:00")
    run(lambda: e.start(sim=False, tomorrow=True))
    assert e.state["day"] == "2026-12-02" and e.state["fired"] == []
    now["t"] = now["t"].replace(hour=20, minute=0)
    e.tick()
    assert e.state["step"] is None and e.state["running"]   # nothing today
    now["t"] = dt.datetime(2026, 12, 2, 8, 0, tzinfo=PARIS)
    run(e.tick)
    assert e.state["step"] == "reveil"
