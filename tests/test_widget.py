"""Stage 7 tests for the standalone Web Widget demo page, static assets, and CORS."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import create_app


def test_root_serves_widget_demo_page() -> None:
    client = TestClient(create_app())

    resp = client.get("/")

    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "/static/widget.css" in resp.text
    assert "/static/widget.js" in resp.text


def test_static_widget_assets_are_served() -> None:
    client = TestClient(create_app())

    css_resp = client.get("/static/widget.css")
    js_resp = client.get("/static/widget.js")

    assert css_resp.status_code == 200
    assert ".df-widget-root" in css_resp.text

    assert js_resp.status_code == 200
    assert "df_widget_session_id" in js_resp.text
    assert "/chat" in js_resp.text


def test_cors_headers_allow_widget_requests() -> None:
    client = TestClient(create_app())

    resp = client.get("/health", headers={"Origin": "https://dataforest.ai"})

    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "*"
