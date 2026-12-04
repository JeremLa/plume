import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import engine as eng

logging.basicConfig(level=logging.INFO)
STATIC = Path(__file__).parent / "static"
engine: eng.Engine | None = None


@asynccontextmanager
async def lifespan(app):
    global engine
    engine = eng.Engine()
    task = asyncio.create_task(engine.run())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def home():
    return RedirectResponse("/jouer")


@app.get("/jouer")
def player():
    return FileResponse(STATIC / "player.html", headers={"Cache-Control": "no-store"})


@app.get("/editer")
def editor():
    return FileResponse(STATIC / "editor.html", headers={"Cache-Control": "no-store"})


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/state")
def state():
    return engine.view()


@app.get("/api/story")
def get_story():
    return engine.story


@app.put("/api/story")
async def put_story(story: dict = Body(...)):
    async with engine.lock:
        errors = engine.save_story(story)
    if errors:
        raise HTTPException(422, detail=errors)
    return {"ok": True}


@app.post("/api/start")
async def start(body: dict = Body(default={})):
    async with engine.lock:
        engine.start(sim=bool(body.get("sim")), catch_up=bool(body.get("catch_up")),
                     tomorrow=bool(body.get("tomorrow")))
    return engine.view()


@app.post("/api/stop")
async def stop():
    async with engine.lock:
        engine.stop()
    return engine.view()


@app.post("/api/answer")
async def answer(body: dict = Body(...)):
    async with engine.lock:
        engine.answer(int(body.get("choice", -1)), body.get("seq"))
    return engine.view()


@app.post("/api/goto")
async def goto(body: dict = Body(...)):
    sid = body.get("step")
    async with engine.lock:
        if not engine.step(sid):
            raise HTTPException(404, "unknown step")
        if not engine.state["running"]:
            engine.start(sim=True)
        if engine.step(sid).get("at") and sid not in engine.state["fired"]:
            engine.state["fired"].append(sid)
            if engine.state["sim"]:
                engine.state["sim_clock"] = engine.step(sid)["at"]
        engine.goto(sid)
    return engine.view()


@app.post("/api/next_time")
async def next_time():
    async with engine.lock:
        engine.skip_to_next_time()
    return engine.view()


@app.post("/api/skip_auto")
async def skip_auto():
    async with engine.lock:
        engine.skip_auto()
    return engine.view()


@app.post("/api/repeat")
async def repeat():
    async with engine.lock:
        engine.repeat()
    return engine.view()


@app.post("/api/output")
async def output(body: dict = Body(...)):
    async with engine.lock:
        engine.set_output(body.get("output", ""))
    return engine.view()


@app.get("/api/speakers")
async def speakers():
    if not eng.HA_TOKEN:
        return []
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(f"{eng.HA_URL}/api/states", headers={"Authorization": f"Bearer {eng.HA_TOKEN}"})
            r.raise_for_status()
    except httpx.HTTPError:
        return []
    return [{"id": s["entity_id"], "name": s["attributes"].get("friendly_name", s["entity_id"]), "state": s["state"]}
            for s in r.json() if s["entity_id"].startswith("media_player.")]


@app.post("/api/test_speaker")
async def test_speaker(body: dict = Body(...)):
    try:
        await engine._speak_google(body.get("speaker") or engine.story.get("speaker"),
                                   body.get("text") or "Test, un, deux, trois !", engine.story.get("volume"),
                                   body.get("voice") or engine.story.get("voice") or None, engine.story.get("rate") or None)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, str(exc))
    return {"ok": True}
