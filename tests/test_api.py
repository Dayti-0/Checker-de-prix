"""HTTP API and web front: routes, validation, security, static files."""

import json

import pytest
from fastapi.testclient import TestClient

from backend.config import APP_VERSION
from backend.errors import validation_message
from backend.main import create_app
from backend.services import location as location_service
from tests.conftest import FakeScraper, make_registry, make_settings, product

OIL = product("fake", "Huile de tournesol 1L", 2.49, id="fake:1")


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    clients = []

    def factory(*scrapers, **overrides):
        settings = make_settings(tmp_path, **overrides)
        monkeypatch.setattr(location_service, "get_settings", lambda: settings)
        scrapers = scrapers or (FakeScraper(products=[OIL]),)
        client = TestClient(create_app(settings, registry=make_registry(*scrapers)),
                            base_url=overrides.pop("base_url", "http://testserver"))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


def test_health_and_stores(client):
    assert client.get("/api/health").json() == {"status": "ok", "version": APP_VERSION, "stores": ["fake"]}
    stores = client.get("/api/stores").json()
    assert stores[0]["key"] == "fake" and stores[0]["requires_location"] is False


def test_search(client):
    response = client.get("/api/search", params={"q": "huile de tournesol"})
    assert response.status_code == 200
    body = response.json()
    assert [p["name"] for p in body["results"]] == ["Huile de tournesol 1L"]
    assert body["stores"][0]["status"] == "ok"
    assert response.headers["x-request-id"]


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"q": ""}, "« recherche » ne doit pas être vide"),
        ({"q": "x" * 101}, "« recherche » : 100 caractères maximum"),
        ({"q": "lait", "postal_code": "34"}, "« code postal » : format invalide (5 chiffres attendus)"),
        ({}, "« recherche » est obligatoire"),
    ],
)
def test_search_validation_errors_are_in_french(client, params, message):
    response = client.get("/api/search", params=params)
    assert response.status_code == 422
    assert response.json()["detail"] == f"Paramètres invalides : {message}."


def test_search_rejects_blank_queries_and_unknown_stores(client):
    assert client.get("/api/search", params={"q": "   "}).json()["detail"] == "Recherche vide."
    response = client.get("/api/search", params={"q": "lait", "stores": "inconnu"})
    assert (response.status_code, response.json()["detail"]) == (400, "Aucune enseigne valide sélectionnée.")


def test_stream(make_client):
    client = make_client(FakeScraper("aldi", products=[product("aldi", "Farine", 0.79)]),
                         FakeScraper("lidl", products=[]))
    response = client.get("/api/search/stream", params={"q": "farine"})
    assert response.headers["content-type"].startswith("application/x-ndjson")
    events = [json.loads(line) for line in response.text.splitlines()]
    assert [e["type"] for e in events] == ["start", "store", "store", "done"]
    assert [s["store"] for s in events[0]["stores"]] == ["aldi", "lidl"]
    by_store = {e["store"]["store"]: e for e in events[1:3]}
    assert by_store["aldi"]["results"][0]["price"] == 0.79
    assert by_store["lidl"]["store"]["status"] == "empty"


def test_basket(client):
    response = client.post("/api/basket/compare",
                           json={"items": [{"query": "huile de tournesol", "quantity": 3}]})
    assert response.status_code == 200
    body = response.json()
    assert (body["cheapest_store"], body["stores"][0]["total"]) == ("fake", 7.47)
    too_many = client.post("/api/basket/compare", json={"items": [{"query": "a"}] * 31})
    assert too_many.json()["detail"] == "Paramètres invalides : « liste de courses » : 30 éléments maximum."


def test_price_history(client):
    assert client.get("/api/products/fake:1/history").status_code == 404
    client.get("/api/search", params={"q": "huile de tournesol"})
    history = client.get("/api/products/fake:1/history").json()
    assert history["name"] == "Huile de tournesol 1L"
    assert [p["price"] for p in history["points"]] == [2.49]


def test_status(client):
    assert client.get("/api/status").json()["stores"][0]["status"] == "unknown"
    client.get("/api/search", params={"q": "huile"})
    assert client.get("/api/status").json()["stores"][0]["status"] == "ok"


def test_default_postal_code_is_used(make_client):
    scraper = FakeScraper(products=[OIL], requires_location=True)
    client = make_client(scraper)
    assert client.get("/api/search", params={"q": "huile"}).json()["stores"][0]["status"] == "location_required"
    assert client.post("/api/config/location", json={"postal_code": "34000"}).status_code == 200
    assert client.get("/api/config/stores").json()["postal_code"] == "34000"
    assert client.get("/api/search", params={"q": "huile"}).json()["stores"][0]["status"] == "ok"
    assert scraper.calls == [("huile", "34000")]


def test_admin_endpoint_protection(make_client):
    production = make_client(env="production")
    response = production.post("/api/config/location", json={"postal_code": "34000"})
    assert response.status_code == 403

    protected = make_client(admin_token="s3cret-token")
    assert protected.post("/api/config/location", json={"postal_code": "34000"}).status_code == 401
    wrong = protected.post("/api/config/location", json={"postal_code": "34000"},
                           headers={"Authorization": "Bearer nope"})
    assert (wrong.status_code, wrong.headers["www-authenticate"]) == (401, "Bearer")
    ok = protected.post("/api/config/location", json={"postal_code": "34000"},
                        headers={"Authorization": "Bearer s3cret-token"})
    assert ok.status_code == 200
    invalid = protected.post("/api/config/location", json={"postal_code": "abc"},
                             headers={"Authorization": "Bearer s3cret-token"})
    assert invalid.json()["detail"] == "Paramètres invalides : Le code postal doit contenir 5 chiffres."


def test_rate_limit(make_client):
    client = make_client(rate_limit_per_minute=2)
    for _ in range(2):
        assert client.get("/api/search", params={"q": "huile"}).status_code == 200
    limited = client.get("/api/search", params={"q": "huile"})
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1
    assert limited.json()["detail"] == "Trop de requêtes, patientez quelques secondes."
    assert client.get("/api/stores").status_code == 200  # cheap endpoints are not limited


def test_security_headers(client):
    headers = client.get("/").headers
    assert "script-src 'self'" in headers["content-security-policy"]
    assert "unsafe-inline" not in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert "strict-transport-security" not in headers
    docs = client.get("/api/docs").headers["content-security-policy"]
    assert "cdn.jsdelivr.net" in docs


def test_hsts_in_production_over_https(make_client):
    client = make_client(env="production", base_url="https://testserver")
    assert client.get("/api/health").headers["strict-transport-security"].startswith("max-age=")


def test_web_front_routes(client):
    index = client.get("/")
    assert index.status_code == 200 and "PrixMalin" in index.text
    assert "{{VERSION}}" not in index.text
    assert index.headers["cache-control"] == "no-cache"
    assert client.head("/").status_code == 200

    worker = client.get("/sw.js")
    assert worker.headers["content-type"].startswith("text/javascript")
    assert f'const VERSION = "{APP_VERSION}"' in worker.text

    manifest = client.get("/manifest.webmanifest")
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    assert manifest.json()["lang"] == "fr"
    assert client.get("/favicon.ico").headers["content-type"] == "image/x-icon"

    assert client.get("/static/js/app.js").headers["cache-control"] == "no-cache"
    assert client.get("/static/icons/icon-192.png").headers["cache-control"] == "public, max-age=604800"


def test_not_found_and_path_traversal(client):
    missing = client.get("/api/inconnu")
    assert (missing.status_code, missing.json()["detail"]) == (404, "Ressource introuvable.")
    assert client.get("/static/%2e%2e/backend/config.py").status_code == 404
    assert client.get("/static/..%2fbackend/config.py").status_code == 404


def test_geo_endpoints(client, monkeypatch):
    async def communes(postal_code):
        return ["Montpellier"]

    async def reverse(lat, lon):
        return ("34000", "Montpellier") if lat > 43 else None

    monkeypatch.setattr(location_service, "lookup_communes", communes)
    monkeypatch.setattr(location_service, "reverse_geocode", reverse)
    assert client.get("/api/geo/communes", params={"postal_code": "34000"}).json() == {
        "postal_code": "34000", "communes": ["Montpellier"]}
    assert client.get("/api/geo/reverse", params={"lat": 43.61, "lon": 3.87}).json() == {
        "postal_code": "34000", "city": "Montpellier"}
    assert client.get("/api/geo/reverse", params={"lat": 42.5, "lon": 3.0}).status_code == 404
    out_of_france = client.get("/api/geo/reverse", params={"lat": 10, "lon": 3.0})
    assert out_of_france.json()["detail"] == "Paramètres invalides : « latitude » : valeur minimale 41.0."


def test_validation_message_fallbacks():
    assert validation_message({"type": "json_invalid", "loc": ("body", 12)}) == "corps de la requête : JSON invalide"
    assert validation_message({"type": "missing", "loc": ("body",)}) == "« corps de la requête » est obligatoire"
    assert validation_message({"type": "int_parsing", "loc": ("body", "items", 0, "quantity")}) == \
        "« quantité » : nombre attendu"
    assert validation_message({"type": "something_new", "loc": ("query", "zz")}) == "« zz » : valeur invalide"
