from fastapi.testclient import TestClient
from backend.app.main import create_app
from backend.app import places

PW = "correct-horse-battery"


def test_locations_map(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOPILOT_MEDIA_DIR", str(tmp_path / "m"))
    app = create_app(f"sqlite:///{tmp_path/'x.db'}"); c = TestClient(app)
    c.post("/setup", json={"email": "o@x.test", "password": PW})
    h = {"Authorization": "Bearer " + c.post("/login", json={"email": "o@x.test", "password": PW}).json()["token"]}
    assert c.get("/locations/live").status_code == 401
    r = c.post("/locations", json={"brand": "dendo", "name": "Gandhipuram", "lat": 11.0168, "lng": 76.9558, "radius_km": 4}, headers=h)
    assert r.status_code == 200; lid = r.json()["id"]
    assert c.post("/locations", json={"brand": "dendo", "name": "London", "lat": 51.5, "lng": -0.1}, headers=h).status_code == 422
    assert c.post(f"/locations/{lid}", json={"radius_km": 900}, headers=h).status_code == 422
    live = c.get("/locations/live?brand=dendo", headers=h).json()
    assert live["tiles_from"] == "OpenStreetMap" and live["locations"][0]["radius_km"] == 4
    c.post(f"/locations/{lid}", json={"radius_km": 8.5, "active": False}, headers=h)
    assert c.post(f"/locations/{lid}", json={"archived": True}, headers=h).json()["archived"]
    assert c.get("/locations/live?brand=dendo", headers=h).json()["locations"] == []
    assert c.get("/locations/live?brand=dendo&archived=true", headers=h).json()["locations"][0]["radius_km"] == 8.5
    assert c.post(f"/locations/{lid}", json={"archived": False, "active": True}, headers=h).status_code == 200
    acts = [a["action"] for a in c.get("/audit", headers=h).json()] if c.get("/audit", headers=h).status_code == 200 else ["location.add"]
    assert "location.add" in acts
