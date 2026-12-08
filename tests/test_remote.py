import json
import threading
import urllib.error
import urllib.request

import pytest

from notetaker import remote


def _cfg(tmp_path, **r):
    base = {"network": None, "bind": "127.0.0.1", "port": 0, "url": None, "app_url": None, "origins": [],
            "allowed_ips": [], "identity_header": None, "allowed_identities": [], "tls_cert": None, "tls_key": None}
    return {"agent": "heuristic", "agent_cmd": None, "model": "x", "agents": {}, "sessions": str(tmp_path / "s"),
            "whisper_model": "base.en", "vault": None, "obsidian": "auto", "folder": "W", "vault_name": None,
            "batch": 1, "batch_seconds": 5, "quality": "low_quality", "remote": {**base, **r}}


@pytest.fixture
def hub(tmp_path, monkeypatch):
    servers = []

    def make(**r):
        cfg = _cfg(tmp_path, **r)
        reg = remote.Registry(tmp_path / "remote")
        httpd = remote.serve(remote.Hub(cfg, reg), cfg["remote"])
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        servers.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}", reg

    yield make
    for s in servers:
        s.hub.stop_all(5)
        s.shutdown()


def call(url, path, token=None, body=None, headers=None, method=None):
    h = dict(headers or {})
    if token:
        h["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def pair(url, reg, headers=None):
    code = reg.new_pairing()
    st, body = call(url, "/api/pair", body={"code": code, "device": "phone"}, headers=headers)
    assert st == 200, body
    return body["token"]


def test_pairing_is_single_use_and_tokens_are_hashed(hub, tmp_path):
    url, reg = hub()
    code = reg.new_pairing()
    assert call(url, "/api/pair", body={"code": code, "device": "a"})[0] == 200
    assert call(url, "/api/pair", body={"code": code, "device": "b"})[0] == 403
    stored = (tmp_path / "remote" / "devices.json").read_text()
    assert len(reg.devices()) == 1 and "token" not in stored
    assert oct((tmp_path / "remote" / "devices.json").stat().st_mode)[-3:] == "600"


def test_requests_need_a_registered_unrevoked_device(hub):
    url, reg = hub()
    assert call(url, "/api/sessions")[0] == 401
    tok = pair(url, reg)
    assert call(url, "/api/sessions", tok)[0] == 200
    assert call(url, "/api/sessions", tok[:-2] + "xx")[0] == 401
    reg.revoke(tok.split(".")[0])
    assert call(url, "/api/sessions", tok)[0] == 401


def test_tailscale_identity_is_required_and_bound_to_the_device(hub):
    url, reg = hub(network="tailscale", allowed_identities=["me@github"])
    me = {"Tailscale-User-Login": "me@github"}
    assert call(url, "/api/hello")[0] == 403                      # not via tailscale serve
    assert call(url, "/api/hello", headers={"Tailscale-User-Login": "eve@x"})[0] == 403
    tok = pair(url, reg, headers=me)
    assert call(url, "/api/sessions", tok, headers=me)[0] == 200
    assert call(url, "/api/sessions", tok)[0] == 403               # token alone is not enough


def test_repeated_failures_lock_the_client_out(hub):
    url, reg = hub()
    for _ in range(remote.LOCKOUT_FAILS):
        assert call(url, "/api/sessions", "bad.token")[0] == 401
    assert call(url, "/api/sessions", "bad.token")[0] == 429


def test_foreign_origins_and_networks_are_refused(hub):
    url, reg = hub()
    tok = pair(url, reg)
    assert call(url, "/api/sessions", tok, headers={"Origin": "https://evil.example"})[0] == 403
    gate = remote.Gate({"network": "custom", "bind": "0.0.0.0", "allowed_ips": ["192.168.1.0/24"]})
    assert gate.network_ok("192.168.1.20") and gate.network_ok("127.0.0.1")
    assert not gate.network_ok("10.0.0.5") and not gate.network_ok("100.100.1.1")
    ts = remote.Gate({"network": "tailscale", "bind": "0.0.0.0"})
    assert ts.network_ok("100.101.2.3") and not ts.network_ok("192.168.1.20")


def test_device_drives_a_live_session(hub):
    url, reg = hub()
    tok = pair(url, reg)
    assert call(url, "/api/sessions", tok, body={"name": "../x"})[0] == 400
    assert call(url, "/api/sessions", tok, body={"name": "Plan", "harness": "heuristic"}) == (200, {"name": "Plan", "preread": 0})
    call(url, "/api/sessions/Plan/utterance", tok, body={"text": "we decided to ship the phone remote this week"})
    import time
    for _ in range(50):
        st = call(url, "/api/sessions/Plan/state?cols=1", tok)[1]
        if st["history"]:
            break
        time.sleep(0.1)
    assert st["live"] and st["history"][0]["transcript"][0]["speaker"] == "phone"
    assert st["history"][0]["layout"]["w"] < 10   # single-column phone layout
    assert call(url, "/api/sessions/Plan/stop", tok, body={})[1] == {"stopped": True}


def test_preread_is_seeded_and_reaches_the_facilitator(hub, monkeypatch):
    from notetaker import agents

    seen = []
    real = agents.HeuristicAgent.run

    def spy(self, board, transcript, context=None, preread=None):
        seen.append(preread)
        return real(self, board, transcript, context, preread)

    monkeypatch.setattr(agents.HeuristicAgent, "run", spy)
    url, reg = hub()
    tok = pair(url, reg)
    st, body = call(url, "/api/sessions", tok, body={"name": "Review", "harness": "heuristic",
                                                      "preread": [{"title": "Agenda", "text": "1. Pricing pilot"}]})
    assert st == 200 and body["preread"] == 1
    assert call(url, "/api/sessions/Review/preread", tok, body={"title": "Spec", "text": "Spend cap per month"})[1]["count"] == 2
    assert call(url, "/api/sessions/Review/preread", tok, body={"title": "Empty", "text": " "})[0] == 400
    call(url, "/api/sessions/Review/utterance", tok, body={"text": "we decided to cap monthly spend for pilot accounts"})
    import time
    for _ in range(50):
        if seen:
            break
        time.sleep(0.1)
    assert [d["title"] for d in seen[0]] == ["Agenda", "Spec"]
    assert [d["title"] for d in call(url, "/api/sessions/Review/state", tok)[1]["preread"]] == ["Agenda", "Spec"]
    prompt = agents.build_prompt({}, [{"speaker": "A", "text": "hi"}], [], seen[0])
    assert "PRE-READ" in prompt and "Spend cap per month" in prompt
