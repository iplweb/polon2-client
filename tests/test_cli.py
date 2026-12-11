import io
import json
import stat

import pytest

from polon2_client import cli

from .fakes import FakeResponse, FakeSession, tok, token_response

INSTITUTION = "00000000-0000-4000-0000-000000000009"
PASSWORD = "pass" + "word-1"


@pytest.fixture(autouse=True)
def config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for name in ("POLON2_TOKEN_FILE", "POLON2_INSTITUTION", "POLON2_ENV"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _use(monkeypatch, *responses):
    session = FakeSession(*responses)
    monkeypatch.setattr(cli, "session_factory", lambda: session)
    return session


def _run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out=out)
    return code, out.getvalue()


def _institutions(*ids):
    return FakeResponse(
        200,
        {
            "_embedded": {
                "institutionDataResources": [
                    {"institutionId": i, "name": f"Institution {i[-1]}"} for i in ids
                ]
            }
        },
    )


def _login(monkeypatch, *responses, argv=("login",)):
    answers = iter(["user", "123456"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PASSWORD)
    session = _use(monkeypatch, token_response(), *responses)
    return session, *_run(*argv)


def test_login_stores_token_0600_and_single_institution(
    monkeypatch, config_home, capsys
):
    session, code, out = _login(monkeypatch, _institutions(INSTITUTION))

    assert code == 0
    assert session.calls[0]["data"]["totp"] == "123456"
    path = config_home / "polon2-client" / "token-prod.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    state = json.loads(path.read_text())
    assert state["institution"] == INSTITUTION
    assert state["token"]["refresh_token"] == tok("refresh-1")
    assert f"* {INSTITUTION}" in out

    # Never print secrets.
    err = capsys.readouterr()
    for secret in (tok("refresh-1"), tok("access-1"), PASSWORD):
        assert secret not in out + err.out + err.err


def test_login_several_institutions_asks_to_choose(monkeypatch, config_home):
    other = INSTITUTION[:-1] + "8"
    _, code, out = _login(monkeypatch, _institutions(INSTITUTION, other))
    assert code == 0
    assert "--institution" in out
    state = json.loads((config_home / "polon2-client" / "token-prod.json").read_text())
    assert state["institution"] is None


def test_login_rejected(monkeypatch, config_home, capsys):
    answers = iter(["user", "000000"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": PASSWORD)
    _use(monkeypatch, FakeResponse(401, {"error": "invalid_grant"}))
    code, _ = _run("login")
    assert code == 1
    assert "rejected the login" in capsys.readouterr().err
    assert not (config_home / "polon2-client").exists()


def test_not_logged_in(monkeypatch, capsys):
    _use(monkeypatch)
    assert _run("institutions")[0] == 1
    assert "polon2 login" in capsys.readouterr().err


def test_count_employees_and_token_rotation(monkeypatch, config_home):
    _login(monkeypatch, _institutions(INSTITUTION))
    path = config_home / "polon2-client" / "token-prod.json"
    state = json.loads(path.read_text())
    state["token"]["expires_at"] = "2000-01-01T00:00:00+00:00"  # force refresh
    path.write_text(json.dumps(state))

    session = _use(
        monkeypatch,
        token_response("2"),
        FakeResponse(
            200,
            {"content": [{"employeeId": "e1"}], "page": {"totalElements": 1234}},
        ),
    )
    code, out = _run("count", "employees")

    assert (code, out) == (0, "1234\n")
    (api,) = session.api_calls
    assert api["headers"]["institution"] == INSTITUTION
    assert api["url"].endswith("/employees-api/v2.0/employees/find")
    # The rotated refresh token was written back, the institution kept.
    state = json.loads(path.read_text())
    assert state["token"]["refresh_token"] == tok("refresh-2")
    assert state["institution"] == INSTITUTION
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_get_raw_json_and_strip_identity(monkeypatch):
    _login(monkeypatch, _institutions(INSTITUTION))
    pesel = "4405140" + "1359"
    record = {"employeeId": "e1", "pesel": pesel}

    session = _use(monkeypatch, FakeResponse(200, record))
    code, out = _run("get", "employees-api/x", "-p", "a=1")
    assert code == 0
    assert json.loads(out) == record
    assert session.calls[0]["params"] == {"a": "1"}

    _use(monkeypatch, FakeResponse(200, record))
    code, out = _run("get", "--strip-identity", "employees-api/x")
    assert json.loads(out) == {"employeeId": "e1"}


def test_get_without_institution(monkeypatch, config_home, capsys):
    other = INSTITUTION[:-1] + "8"
    _login(monkeypatch, _institutions(INSTITUTION, other))

    _use(monkeypatch)
    assert _run("get", "employees-api/x")[0] == 1
    assert "No institution selected" in capsys.readouterr().err

    session = _use(monkeypatch, FakeResponse(200, {"roles": []}))
    code, _ = _run("get", "--no-institution", "users-api/currentuser/permissions")
    assert code == 0
    assert "institution" not in session.calls[0]["headers"]

    session = _use(monkeypatch, FakeResponse(200, {}))
    assert _run("--institution", other, "get", "x")[0] == 0
    assert session.calls[0]["headers"]["institution"] == other


def test_institutions_and_logout(monkeypatch, config_home):
    _login(monkeypatch, _institutions(INSTITUTION))
    _use(monkeypatch, _institutions(INSTITUTION))
    code, out = _run("institutions")
    assert (code, out) == (0, f"* {INSTITUTION}  Institution 9\n")

    assert _run("logout")[0] == 0
    assert not (config_home / "polon2-client" / "token-prod.json").exists()


def test_env_mismatch(monkeypatch, config_home, capsys):
    _login(monkeypatch, _institutions(INSTITUTION))
    prod = config_home / "polon2-client" / "token-prod.json"
    _use(monkeypatch)
    assert _run("--env", "demo", "--token-file", str(prod), "institutions")[0] == 1
    assert "not 'demo'" in capsys.readouterr().err
