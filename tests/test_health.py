"""/healthz answers GET and HEAD so uptime monitors that only send HEAD work."""


def test_healthz_get(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.text == "ok"


def test_healthz_head(client):
    resp = client.head("/healthz")
    assert resp.status_code == 200
    assert resp.content == b""
