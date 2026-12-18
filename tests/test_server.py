from fastapi.testclient import TestClient

from hf_pull.server import create_app


def test_index_ok():
    with TestClient(create_app()) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert "hf-pull" in response.text


def test_vendor_bootstrap_css():
    with TestClient(create_app()) as client:
        response = client.get("/vendor/bootstrap/css/bootstrap.min.css")
    assert response.status_code == 200
    assert "bootstrap" in response.text.lower() or len(response.content) > 1000


def test_static_app_css():
    with TestClient(create_app()) as client:
        response = client.get("/static/app.css")
    assert response.status_code == 200
