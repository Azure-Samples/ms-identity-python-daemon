"""Drive the real CLI and MSAL; intercept only the HTTP transport."""
import json
import runpy
import socket
import sys
from pathlib import Path
from urllib.parse import parse_qs

import jwt
import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


ROOT = Path(__file__).resolve().parents[1]
AUTH = "https://login.microsoftonline.com/00000000-0000-4000-8000-000000000001"
GRAPH = "https://graph.microsoft.com/v1.0/users"


@pytest.mark.parametrize("variant", ["secret", "certificate"])
@pytest.mark.parametrize("outcome", ["success", "token_error", "graph_error"])
def test_daemon(variant, outcome, monkeypatch, tmp_path, capsys):
    script, = ROOT.glob("*-Call-MsGraph-*/confidential_client_{}_sample.py".format(variant))
    config = dict(client_id="sample-client", authority=AUTH, oidc_authority=None,
                  scope=["https://graph.microsoft.com/.default"], endpoint=GRAPH)
    if variant == "secret":
        config["secret"] = "offline-only"
    else:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = tmp_path / "key.pem"
        pem.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                         serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
        config.update(private_key_file=str(pem), thumbprint="AB" * 20)
    params = tmp_path / "parameters.json"
    params.write_text(json.dumps(config))
    monkeypatch.setattr(sys, "argv", [str(script), str(params)])
    monkeypatch.setattr(socket.socket, "connect",
                        lambda *args: pytest.fail("Offline scenario attempted a socket connection"))
    calls = []

    def send(session, request, **kwargs):
        response = requests.Response()
        response.status_code = 200
        response.request = request
        response.url = request.url
        if request.url == AUTH + "/v2.0/.well-known/openid-configuration":
            data = dict(authorization_endpoint=AUTH + "/authorize", token_endpoint=AUTH + "/token")
        elif request.url.split("?")[0] == "https://login.microsoftonline.com/common/discovery/instance":
            data = {"metadata": []}
        elif request.url == AUTH + "/token":
            calls.append("token")
            form = parse_qs(request.body)
            assert request.method == "POST"
            assert form["grant_type"] == ["client_credentials"]
            assert form["scope"] == config["scope"]
            if variant == "secret":
                assert form["client_secret"] == [config["secret"]]
            else:
                claims = jwt.decode(form["client_assertion"][0], key.public_key(),
                                    algorithms=["RS256"], audience=AUTH + "/token")
                assert claims["sub"] == config["client_id"]
                assert "client_secret" not in form
            data = dict(access_token="offline-token", expires_in=3600, token_type="Bearer")
            if outcome == "token_error":
                response.status_code, data = 400, dict(error="invalid_client")
        elif request.url == GRAPH:
            calls.append("graph")
            assert request.method == "GET"
            assert request.headers["Authorization"] == "Bearer offline-token"
            data = {"value": [{"id": "offline-user"}]}
            if outcome == "graph_error":
                response.status_code, data = 403, {"error": {"code": "Forbidden"}}
        else:
            pytest.fail("Unexpected HTTP destination: " + request.url.split("?")[0])
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    if outcome == "success":
        runpy.run_path(str(script), run_name="__main__")
        assert "offline-user" in capsys.readouterr().out
    else:
        with pytest.raises(SystemExit) as exc:
            runpy.run_path(str(script), run_name="__main__")
        if outcome == "token_error":
            assert exc.value.code == 1
            assert "invalid_client" in capsys.readouterr().out
        else:
            assert "HTTP 403" in str(exc.value)
    assert calls == (["token"] if outcome == "token_error" else ["token", "graph"])
