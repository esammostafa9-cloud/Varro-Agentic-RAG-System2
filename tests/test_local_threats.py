"""A local app with no login must not be usable by other websites open in the same browser."""


class TestDnsRebinding:
    def test_rejects_unknown_host_header(self, client):
        resp = client.get("/api/workspaces", headers={"host": "attacker.example"})
        assert resp.status_code == 400

    def test_accepts_localhost(self, client):
        assert client.get("/api/health", headers={"host": "localhost:8000"}).status_code == 200
        assert client.get("/api/health", headers={"host": "127.0.0.1:8000"}).status_code == 200


class TestCrossSiteWrites:
    def test_blocks_cross_site_upload(self, client, workspace_id):
        resp = client.post(
            f"/api/workspaces/{workspace_id}/documents",
            files={"file": ("x.txt", b"injected instructions", "text/plain")},
            headers={"origin": "https://attacker.example"},
        )
        assert resp.status_code == 403
        docs = client.get(f"/api/workspaces/{workspace_id}/documents").json()["documents"]
        assert docs == []

    def test_blocks_cross_site_delete(self, client):
        ws = client.post("/api/workspaces", json={"name": "Keep me"}).json()["id"]
        resp = client.delete(f"/api/workspaces/{ws}", headers={"origin": "https://attacker.example"})
        assert resp.status_code == 403
        assert ws in [w["id"] for w in client.get("/api/workspaces").json()["workspaces"]]

    def test_blocks_null_origin(self, client):
        resp = client.post("/api/workspaces", json={"name": "x"}, headers={"origin": "null"})
        assert resp.status_code == 403

    def test_allows_same_origin_write(self, client):
        resp = client.post(
            "/api/workspaces",
            json={"name": "Mine"},
            headers={"origin": "http://localhost:8000"},
        )
        assert resp.status_code == 201

    def test_allows_same_origin_on_another_port(self, client):
        resp = client.post(
            "/api/workspaces",
            json={"name": "Port 8765"},
            headers={"origin": "http://localhost:8765", "host": "localhost:8765"},
        )
        assert resp.status_code == 201

    def test_spoofed_port_in_origin_is_blocked(self, client):
        resp = client.post(
            "/api/workspaces",
            json={"name": "x"},
            headers={"origin": "http://localhost:9999", "host": "localhost:8765"},
        )
        assert resp.status_code == 403

    def test_reads_are_not_blocked_by_origin(self, client):
        resp = client.get("/api/health", headers={"origin": "https://attacker.example"})
        assert resp.status_code == 200
        # CORS still stops the attacker's page from reading the response.
        assert "access-control-allow-origin" not in resp.headers
