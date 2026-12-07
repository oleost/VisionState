"""The settings pages' saves: a choice made before is not judged again, limits set for every sensor
are checked against each sensor's own, and a saved review reminder is looked at at once."""

import asyncio

from fastapi.testclient import TestClient

from visionstate import plates
from visionstate.main import create_app
from visionstate.settings import REMINDER_DEFAULTS

from .test_objects import create, settings  # noqa: F401 - fixture


def test_a_plate_model_accepted_once_does_not_stop_later_saves(settings):  # noqa: F811
    """The page sends every choice again: after a plate model without a stated licence was accepted,
    every later save (another backbone, other threads) was refused, with no box left to tick."""
    closed = next(m for m in plates.MODELS.values() if not m.open)
    with TestClient(create_app(settings)) as client:
        current = client.get("/api/v1/settings").json()
        body = {"backbone": current["backbone"], "plate_model": closed.id, "inference_threads": 1}
        assert client.put("/api/v1/settings", json={**body, "plate_model_accepted": True}).status_code == 200
        saved = client.put("/api/v1/settings", json={**body, "inference_threads": 0})
        assert saved.status_code == 200, saved.text
        assert saved.json()["plate_model"] == closed.id and saved.json()["inference_threads"] == 0


def test_threads_chosen_on_a_bigger_machine_do_not_stop_other_saves(settings, monkeypatch):  # noqa: F811
    """A backup from a machine with more CPUs: its thread choice is above this one's, and the page
    sends it with every save."""
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime
        rt.db.set_setting("inference_threads", 8)
        monkeypatch.setattr("visionstate.api.system.os.cpu_count", lambda: 4)
        current = client.get("/api/v1/settings").json()
        assert current["inference_threads"] == 8 and current["threads_max"] == 4
        body = {"backbone": current["backbone"], "plate_model": current["plate_model"], "inference_threads": 8}
        assert client.put("/api/v1/settings", json=body).status_code == 200
        assert client.put("/api/v1/settings", json={**body, "inference_threads": 6}).status_code == 400


def test_global_limits_that_break_a_sensors_own_are_refused(settings):  # noqa: F811
    """A sensor's own match 0.80 and a global ask raised to 0.85: the sensor asked about boxes it
    should have matched, limits its own page refuses."""
    with TestClient(create_app(settings)) as client:
        sid = create(client, name="Drive", objects={"classes": ["dog", "person"]}).json()["id"]
        own = {"teach": {"match_similarity": 0.8}, "faces": {"enabled": True, "match_similarity": 0.4}}
        assert client.patch(f"/api/v1/sensors/{sid}", json={"objects": own}).status_code == 200
        refused = client.put("/api/v1/teach-limits", json={"ask_similarity": 0.85})
        assert refused.status_code == 400 and "Drive" in refused.json()["detail"]
        assert client.put("/api/v1/teach-limits", json={"ask_similarity": 0.75}).status_code == 200
        faces = client.get("/api/v1/face-limits").json()["effective"]
        assert faces["ask_similarity"] <= 0.4  # the face model's own: the test below means something
        refused = client.put("/api/v1/face-limits", json={"ask_similarity": 0.45})
        assert refused.status_code == 400 and "Drive" in refused.json()["detail"], refused.text
        # A sensor that recognises no faces does not stop them.
        off = {"objects": {"faces": {"enabled": False, "match_similarity": 0.4}}}
        assert client.patch(f"/api/v1/sensors/{sid}", json=off).status_code == 200
        assert client.put("/api/v1/face-limits", json={"ask_similarity": 0.45}).status_code == 200
        assert client.put("/api/v1/face-limits", json={}).status_code == 200
        # Sensors with no own value follow the global one.
        assert client.patch(f"/api/v1/sensors/{sid}", json={"objects": {"teach": {}}}).status_code == 200
        assert client.put("/api/v1/teach-limits", json={"ask_similarity": 0.85}).status_code == 200


def test_a_saved_reminder_wakes_the_reminder_at_once(settings):  # noqa: F811
    """Set from the thread that stored it, the asyncio.Event did not wake the loop: a reminder
    turned off stayed up until the next regular look."""
    with TestClient(create_app(settings)) as client:
        rt = client.app.state.runtime

    async def run():
        rt._reminder_wanted = asyncio.Event()
        woken = asyncio.create_task(rt._reminder_wanted.wait())
        await asyncio.sleep(0)
        await rt.set_reminder({**REMINDER_DEFAULTS, "enabled": False})
        await asyncio.wait_for(woken, timeout=1)

    asyncio.run(run())
    assert rt.reminder_rules["enabled"] is False
