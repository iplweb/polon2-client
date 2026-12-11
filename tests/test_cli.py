"""Tests of the ``polon2`` command line tool (HTTP test double, no real data)."""

import csv
import io
import json
import stat
from datetime import UTC, datetime, timedelta

import click
import pytest

from polon2_client import Token, __version__
from polon2_client.cli import _state, main

from .fakes import FakeResponse, FakeSession, tok, token_response

INSTITUTION = "00000000-0000-4000-0000-000000000009"
OTHER = "00000000-0000-4000-0000-000000000008"
EMPLOYEE = "00000000-0000-4000-8000-0000000000e1"
PASSWORD = "pass" + "word-1"
PESEL = "4405140" + "1359"


@pytest.fixture(autouse=True)
def config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for name in (
        "POLON2_TOKEN_FILE",
        "POLON2_INSTITUTION",
        "POLON2_ENV",
        "POLON2_USERNAME",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def token_file(config_home):
    return config_home / "polon2-client" / "token-prod.json"


def use(monkeypatch, *responses):
    session = FakeSession(*responses)
    monkeypatch.setattr(_state, "session_factory", lambda: session)
    return session


def run(capsys, *argv):
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def logged_in(path, institution=INSTITUTION, *, expired=False, name="0", env="prod"):
    now = datetime.now(UTC)
    token = Token(
        tok("access-" + name),
        tok("refresh-" + name),
        now + (timedelta(minutes=-1) if expired else timedelta(minutes=10)),
        now + timedelta(days=30),
        env,
    )
    _state.save_state(path, token, institution)
    return token


def institutions_response(*ids):
    return FakeResponse(
        200,
        {
            "content": [
                {"institutionId": i, "name": f"Institution {i[-1]}", "links": []}
                for i in ids
            ]
        },
    )


def page(items, number=0, total=None, key=None):
    total = len(items) if total is None else total
    if key:
        return FakeResponse(
            200,
            {
                "_embedded": {key: items},
                "page": {"number": number, "totalElements": total, "totalPages": 1},
            },
        )
    size = max(len(items), 1)
    return FakeResponse(
        200,
        {
            "content": items,
            "page": {
                "number": number,
                "totalElements": total,
                "totalPages": -(-total // size) if total else 0,
            },
        },
    )


def prompts(monkeypatch, **answers):
    """Answer click.prompt by the beginning of the prompt text."""

    def fake_prompt(text, *args, **kwargs):
        for start, answer in answers.items():
            if text.lower().startswith(start.replace("_", " ")):
                return answer
        raise AssertionError(f"unexpected prompt {text!r}")

    monkeypatch.setattr(click, "prompt", fake_prompt)


# --- general ---


def test_no_arguments_shows_help(capsys):
    code, out, err = run(capsys)
    assert code == 0
    text = out + err
    assert "Usage: polon2" in text
    for command in ("auth", "institutions", "people", "projects", "api"):
        assert f"  {command} " in text
    assert "Exit codes" in text


def test_version(capsys):
    code, out, _ = run(capsys, "--version")
    assert (code, out.strip()) == (0, f"polon2 {__version__}")


def test_group_without_subcommand_shows_help(capsys):
    code, out, err = run(capsys, "people")
    assert code == 0
    assert "disciplines" in out + err


def test_every_command_has_help_with_examples(capsys):
    from polon2_client.cli import cli

    def walk(command, path):
        yield path, command
        for name, sub in getattr(command, "commands", {}).items():
            if not sub.hidden:
                yield from walk(sub, [*path, name])

    for path, command in walk(cli, []):
        code, out, _ = run(capsys, *path, "--help")
        assert code == 0, path
        assert command.help, path
        if path:
            assert "Examples:" in out or "Install:" in out, path


def test_typo_suggests_command(capsys):
    code, _, err = run(capsys, "peple", "list")
    assert code == 2
    assert "Did you mean 'people'?" in err


def test_missing_id_explains_where_to_find_it(capsys):
    code, _, err = run(capsys, "people", "disciplines")
    assert code == 2
    assert "polon2 people search" in err


def test_completion_scripts(capsys):
    for shell in ("bash", "zsh", "fish"):
        code, out, _ = run(capsys, "completion", shell)
        assert code == 0
        assert "_POLON2_COMPLETE" in out


# --- auth ---


def test_login_stores_token_0600_and_single_institution(
    monkeypatch, capsys, token_file
):
    prompts(monkeypatch, mcl="user", password=PASSWORD, otp="123456")
    session = use(monkeypatch, token_response(), institutions_response(INSTITUTION))

    code, out, err = run(capsys, "auth", "login")

    assert code == 0
    assert session.calls[0]["data"]["totp"] == "123456"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(token_file.parent.stat().st_mode) == 0o700
    state = json.loads(token_file.read_text())
    assert state["institution"] == INSTITUTION
    assert state["token"]["refresh_token"] == tok("refresh-1")
    assert "Default institution: Institution 9" in err
    for secret in (tok("refresh-1"), tok("access-1"), PASSWORD):
        assert secret not in out + err


def test_login_options_and_password_stdin(monkeypatch, capsys, token_file):
    monkeypatch.setattr("sys.stdin", io.StringIO(PASSWORD + "\n"))
    session = use(monkeypatch, token_response(), institutions_response(INSTITUTION))
    code, _, _ = run(
        capsys, "auth", "login", "-u", "user", "--otp", "654321", "--password-stdin"
    )
    assert code == 0
    form = session.calls[0]["data"]
    assert (form["username"], form["password"], form["totp"]) == (
        "user",
        PASSWORD,
        "654321",
    )


def test_login_several_institutions_asks_to_choose(monkeypatch, capsys, token_file):
    prompts(monkeypatch, mcl="user", password=PASSWORD, otp="123456")
    use(monkeypatch, token_response(), institutions_response(INSTITUTION, OTHER))
    code, _, err = run(capsys, "auth", "login")
    assert code == 0
    assert "polon2 institutions use" in err
    assert json.loads(token_file.read_text())["institution"] is None


def test_login_keeps_the_chosen_institution(monkeypatch, capsys, token_file):
    logged_in(token_file, OTHER)
    prompts(monkeypatch, mcl="user", password=PASSWORD, otp="123456")
    use(monkeypatch, token_response(), institutions_response(INSTITUTION, OTHER))
    assert run(capsys, "auth", "login")[0] == 0
    assert json.loads(token_file.read_text())["institution"] == OTHER


def test_login_rejected(monkeypatch, capsys, config_home):
    prompts(monkeypatch, mcl="user", password=PASSWORD, otp="000000")
    use(monkeypatch, FakeResponse(401, {"error": "invalid_grant"}))
    code, _, err = run(capsys, "auth", "login")
    assert code == 4
    assert "rejected the login" in err
    assert "OTP code" in err
    assert not (config_home / "polon2-client").exists()


def test_not_logged_in(monkeypatch, capsys):
    use(monkeypatch)
    code, _, err = run(capsys, "people", "list")
    assert code == 4
    assert "not logged in" in err
    assert "polon2 auth login" in err


def test_session_expired(monkeypatch, capsys, token_file):
    logged_in(token_file, expired=True)
    use(monkeypatch, FakeResponse(400, {"error": "invalid_grant"}))
    code, _, err = run(capsys, "people", "count")
    assert code == 4
    assert "session has expired" in err
    assert "polon2 auth login" in err


def test_status_offline(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch)
    code, out, _ = run(capsys, "auth", "status", "--offline")
    assert code == 0
    assert "(prod)" in out
    assert "Session valid:   until" in out
    assert INSTITUTION in out
    assert tok("refresh-0") not in out and tok("access-0") not in out


def test_status_online(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(
        monkeypatch,
        FakeResponse(200, {"data": {"username": "jan@example.edu.pl"}}),
        institutions_response(INSTITUTION, OTHER),
    )
    code, out, _ = run(capsys, "auth", "status")
    assert code == 0
    assert "Logged in as:    jan@example.edu.pl" in out
    assert "Institution:     Institution 9" in out
    assert "Roles in:        2 institution(s)" in out


def test_status_not_logged_in(capsys):
    assert run(capsys, "auth", "status")[0] == 4


def test_refresh_writes_new_token_and_keeps_institution(
    monkeypatch, capsys, token_file
):
    logged_in(token_file)
    use(monkeypatch, token_response("2"))
    code, out, err = run(capsys, "auth", "refresh")
    assert code == 0
    assert "Session renewed" in err
    state = json.loads(token_file.read_text())
    assert state["token"]["refresh_token"] == tok("refresh-2")
    assert state["institution"] == INSTITUTION
    assert tok("refresh-2") not in out + err


def test_logout(capsys, token_file):
    logged_in(token_file)
    assert run(capsys, "auth", "logout")[0] == 0
    assert not token_file.exists()
    code, _, err = run(capsys, "auth", "logout")
    assert code == 0
    assert "Not logged in" in err


def test_env_mismatch(capsys, token_file):
    logged_in(token_file)
    code, _, err = run(
        capsys, "--env", "demo", "--token-file", str(token_file), "people", "count"
    )
    assert code == 2
    assert "not 'demo'" in err


def test_refreshed_token_is_written_back(monkeypatch, capsys, token_file):
    logged_in(token_file, expired=True)
    session = use(monkeypatch, token_response("2"), page([{"employeeId": "e1"}], 0, 7))
    assert run(capsys, "people", "count") == (0, "7\n", "")
    assert len(session.token_calls) == 1
    state = json.loads(token_file.read_text())
    assert state["token"]["refresh_token"] == tok("refresh-2")
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600


def test_refresh_reuses_token_refreshed_by_another_process(monkeypatch, token_file):
    """MCL revokes the session when an old refresh token is used again."""
    from polon2_client.cli._state import AppContext

    logged_in(token_file, expired=True)
    session = use(monkeypatch, FakeResponse(200, {"ok": 1}))
    client = AppContext(token_file=str(token_file)).client()
    # Meanwhile another polon2 process refreshed and saved a new token.
    logged_in(token_file, name="other")

    assert client.get("x") == {"ok": 1}
    assert session.token_calls == []
    assert session.calls[0]["headers"]["Authorization"] == "Bearer " + tok(
        "access-other"
    )


def test_refresh_uses_the_newest_stored_refresh_token(monkeypatch, token_file):
    from polon2_client.cli._state import AppContext

    logged_in(token_file, expired=True)
    session = use(monkeypatch, token_response("2"), FakeResponse(200, {}))
    client = AppContext(token_file=str(token_file)).client()
    logged_in(token_file, expired=True, name="other")  # rotated, but expired
    client.get("x")
    assert session.token_calls[0]["data"]["refresh_token"] == tok("refresh-other")


# --- institutions ---


def test_institutions_list_is_the_default(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, institutions_response(INSTITUTION, OTHER))
    code, out, _ = run(capsys, "institutions")
    assert code == 0
    assert out.splitlines() == [
        f"*\t{INSTITUTION}\tInstitution 9",
        f"\t{OTHER}\tInstitution 8",
    ]


def test_institutions_list_json(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, institutions_response(INSTITUTION))
    code, out, _ = run(capsys, "institutions", "list", "-o", "json")
    assert json.loads(out) == [
        {"default": "*", "id": INSTITUTION, "name": "Institution 9"}
    ]


@pytest.mark.parametrize("choice", ["2", OTHER, "tion 8"])
def test_institutions_use(monkeypatch, capsys, token_file, choice):
    logged_in(token_file, None)
    use(monkeypatch, institutions_response(INSTITUTION, OTHER))
    code, _, err = run(capsys, "institutions", "use", choice)
    assert code == 0
    assert "Default institution: Institution 8" in err
    state = json.loads(token_file.read_text())
    assert state["institution"] == OTHER
    assert state["token"]["refresh_token"] == tok("refresh-0")


def test_institutions_use_ambiguous_or_unknown(monkeypatch, capsys, token_file):
    logged_in(token_file, None)
    use(monkeypatch, institutions_response(INSTITUTION, OTHER))
    code, _, err = run(capsys, "institutions", "use", "Institution")
    assert code == 2
    assert "matches 2 institutions" in err

    use(monkeypatch, institutions_response(INSTITUTION, OTHER))
    code, _, err = run(capsys, "institutions", "use", "nope")
    assert code == 2
    assert "1. Institution 9; 2. Institution 8" in err


def test_institutions_use_without_argument_not_a_tty(monkeypatch, capsys, token_file):
    logged_in(token_file, None)
    use(monkeypatch, institutions_response(INSTITUTION, OTHER))
    code, _, err = run(capsys, "institutions", "use")
    assert code == 2
    assert "polon2 institutions list" in err


def test_institutions_use_unset(capsys, token_file):
    logged_in(token_file)
    assert run(capsys, "institutions", "use", "--unset")[0] == 0
    assert json.loads(token_file.read_text())["institution"] is None


def test_institutions_current(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(
        monkeypatch,
        institutions_response(INSTITUTION),
        FakeResponse(200, {"mainInstitutionId": "m1", "mainInstitutionName": "Main"}),
    )
    code, out, _ = run(capsys, "institutions", "current")
    assert code == 0
    assert "Institution 9" in out
    assert "Main" in out
    assert session.api_calls[1]["headers"]["institution"] == INSTITUTION


def test_no_institution_selected(monkeypatch, capsys, token_file):
    logged_in(token_file, None)
    use(monkeypatch)
    code, _, err = run(capsys, "people", "list")
    assert code == 2
    assert "polon2 institutions use" in err


def test_institution_option_after_the_command(monkeypatch, capsys, token_file):
    logged_in(token_file, None)
    session = use(monkeypatch, page([], 0, 0))
    assert run(capsys, "people", "count", "-i", OTHER)[0] == 0
    assert session.calls[0]["headers"]["institution"] == OTHER

    session = use(monkeypatch, page([], 0, 0))
    assert run(capsys, "--institution", OTHER, "projects", "count")[0] == 0
    assert session.calls[0]["headers"]["institution"] == OTHER


# --- people ---

PEOPLE = [
    {
        "employeeId": f"e{i}",
        "name": "Name",
        "surname": f"Surname{i}",
        "birthYear": 1980 + i,
        "employeeType": "EMPLOYEE",
        "pesel": PESEL,
        "documentType": "PESEL",
        "number": PESEL,
    }
    for i in range(1, 4)
]


def test_people_list_tsv_and_limit(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, page(PEOPLE[:2], 0, 220))
    code, out, err = run(capsys, "people", "list", "--limit", "2")
    assert code == 0
    assert out.splitlines() == [
        "e1\tSurname1\tName\t\t1981\tEMPLOYEE",
        "e2\tSurname2\tName\t\t1982\tEMPLOYEE",
    ]
    assert "Showing 2 of 220 employees" in err
    assert session.calls[0]["params"] == {"page": 0, "size": 2}
    assert PESEL not in out + err


def test_people_list_table(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, page(PEOPLE[:1]))
    code, out, _ = run(capsys, "people", "list", "-o", "table")
    assert code == 0
    assert "employeeId" in out and "Surname1" in out
    assert "secondName" not in out  # empty in every record


def test_people_list_json_strips_identity(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, page(PEOPLE[:1]))
    code, out, _ = run(capsys, "people", "list", "-o", "json")
    (record,) = json.loads(out)
    assert record["employeeId"] == "e1"
    assert "pesel" not in record and "number" not in record
    assert record["documentType"] == "PESEL"

    use(monkeypatch, page(PEOPLE[:1]))
    code, out, _ = run(capsys, "people", "list", "-o", "jsonl", "--with-identity")
    assert json.loads(out)["pesel"] == PESEL


def test_people_list_columns(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, page(PEOPLE[:2]))
    code, out, _ = run(capsys, "people", "list", "-c", "surname,birthYear", "-o", "csv")
    assert list(csv.reader(io.StringIO(out))) == [
        ["surname", "birthYear"],
        ["Surname1", "1981"],
        ["Surname2", "1982"],
    ]
    use(monkeypatch, page(PEOPLE[:1]))
    code, out, _ = run(capsys, "people", "list", "-c", "surname", "-o", "jsonl")
    assert json.loads(out) == {"surname": "Surname1"}


def test_people_list_filters(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, page([]))
    code, _, err = run(
        capsys,
        "people",
        "list",
        "--surname",
        "Nowak",
        "--from",
        "2022-01-01",
        "--to",
        "2025-12-31",
        "--other",
        "managerial-function",
        "--work-character",
        "pbt",
        "--sort",
        "surname,asc",
        "-f",
        "position=7",
        "--all",
    )
    assert code == 0
    assert "No employees found" in err
    assert session.calls[0]["params"] == {
        "surname": "Nowak",
        "employmentFrom": "2022-01-01",
        "employmentTo": "2025-12-31",
        "employmentPeriod": "EMPLOYMENT_PERIOD",
        "otherFilters": ["MANAGERIAL_FUNCTION"],
        "workCharacter": "PBT",
        "position": "7",
        "sort": ["surname,asc"],
        "page": 0,
        "size": 100,
    }


def test_people_list_bad_date(capsys):
    code, _, err = run(capsys, "people", "list", "--from", "1.1.2022")
    assert code == 2
    assert "--from" in err


def test_people_list_all_pages(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(
        monkeypatch,
        FakeResponse(
            200,
            {"content": PEOPLE[:2], "page": {"totalElements": 3, "totalPages": 2}},
        ),
        FakeResponse(
            200,
            {"content": PEOPLE[2:], "page": {"totalElements": 3, "totalPages": 2}},
        ),
    )
    code, out, err = run(capsys, "people", "list", "--all", "--page-size", "2")
    assert code == 0
    assert len(out.splitlines()) == 3
    assert "Showing" not in err
    assert [c["params"]["page"] for c in session.calls] == [0, 1]


def test_people_search(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, page([]), page([]))
    run(capsys, "people", "search", "Kowalski")
    run(capsys, "people", "search", "Jan Maria Kowalska")
    assert session.calls[0]["params"]["surname"] == "Kowalski"
    assert {k: session.calls[1]["params"][k] for k in ("name", "surname")} == {
        "name": "Jan",
        "surname": "Maria Kowalska",
    }


def test_people_count_with_filter(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, page(PEOPLE[:1], 0, 42))
    assert run(
        capsys, "people", "count", "--period", "on-day", "--from", "2024-10-01"
    ) == (
        0,
        "42\n",
        "",
    )
    assert session.calls[0]["params"] == {
        "employmentPeriod": "EMPLOYMENT_ON_DAY",
        "employmentFrom": "2024-10-01",
        "page": 0,
        "size": 1,
    }


def test_people_export_to_file(monkeypatch, capsys, token_file, tmp_path):
    logged_in(token_file)
    use(monkeypatch, page(PEOPLE))
    target = tmp_path / "people.csv"
    code, out, err = run(capsys, "people", "export", "-o", "csv", "--file", str(target))
    assert code == 0
    assert out == ""
    assert "Wrote 3 employees" in err
    rows = list(csv.reader(target.open()))
    assert rows[0][:2] == ["employeeId", "surname"]
    assert len(rows) == 4
    assert PESEL not in target.read_text()


def test_people_export_jsonl_to_stdout(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, page(PEOPLE))
    code, out, _ = run(capsys, "people", "export")
    assert [json.loads(line)["employeeId"] for line in out.splitlines()] == [
        "e1",
        "e2",
        "e3",
    ]


DETAILS = {
    "employeeInInstitutionId": EMPLOYEE,
    "identificationData": {
        "pesel": PESEL,
        "documentType": "PESEL",
        "documentNumber": None,
    },
    "personalData": {"name": "Name", "surname": "Surname"},
    "additionalData": {"orcid": "0000-0000-0000-0000"},
}


def test_people_get(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, FakeResponse(200, DETAILS))
    code, out, _ = run(capsys, "people", "get", EMPLOYEE)
    assert code == 0
    data = json.loads(out)
    assert data["personalData"]["surname"] == "Surname"
    assert "pesel" not in data["identificationData"]
    assert session.calls[0]["url"].endswith(f"/v2.1/employee/{EMPLOYEE}/details")

    use(monkeypatch, FakeResponse(200, DETAILS))
    code, out, _ = run(capsys, "people", "get", EMPLOYEE, "-o", "table")
    assert "personalData.surname" in out
    assert "additionalData.orcid" in out
    assert PESEL not in out


def test_people_get_not_found(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, FakeResponse(404, ["Podana strona nie istnieje w systemie."]))
    code, _, err = run(capsys, "people", "get", "nope")
    assert code == 1
    assert "Not found (HTTP 404): Podana strona nie istnieje" in err


def test_permission_denied_hint(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, FakeResponse(403, {"exception": "Access Denied"}))
    code, _, err = run(capsys, "people", "list")
    assert code == 1
    assert "refused access (HTTP 403): Access Denied" in err
    assert "_PODGLAD" in err


STATEMENTS = {
    "myInstDisciplineStatement": None,
    "otherInstDisciplineStatements": [
        {
            "institutionId": "i1",
            "institutionName": "University",
            "disciplineStatements": [
                {
                    "disciplineStatementId": "s1",
                    "statementFrom": "2023-10-01",
                    "discipline1": {
                        "discipline": {"code": "DS010101", "label": "first"},
                        "research": True,
                    },
                    "discipline2": {
                        "discipline": {"code": "DS010102", "label": "second"},
                        "research": True,
                    },
                    "participations": [
                        {
                            "fromDate": "2024-10-01",
                            "discipline1Percentage": 75,
                            "discipline2Percentage": 25,
                        },
                        {
                            "fromDate": "2023-10-01",
                            "discipline1Percentage": 50,
                            "discipline2Percentage": 50,
                        },
                    ],
                    "employmentPeriod": {"employmentFrom": "2020-01-01"},
                }
            ],
        }
    ],
    "_links": {},
}


def test_people_disciplines(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, FakeResponse(200, STATEMENTS))
    code, out, _ = run(capsys, "people", "disciplines", EMPLOYEE, "-o", "csv")
    assert code == 0
    header, row = list(csv.reader(io.StringIO(out)))
    record = dict(zip(header, row, strict=True))
    assert record["institution"] == "University"
    assert record["discipline1"] == "first"
    assert record["discipline2"] == "second"
    assert record["shares"] == "50% / 50% from 2023-10-01; 75% / 25% from 2024-10-01"
    assert session.calls[0]["url"].endswith("/actualDisciplineStatements")

    session = use(monkeypatch, FakeResponse(200, STATEMENTS))
    code, out, _ = run(
        capsys, "people", "disciplines", EMPLOYEE, "--archive", "-o", "json"
    )
    assert json.loads(out) == STATEMENTS
    assert session.calls[0]["url"].endswith("/archiveDisciplineStatements")

    use(monkeypatch, FakeResponse(200, STATEMENTS))
    code, out, _ = run(
        capsys, "people", "disciplines", EMPLOYEE, "-c", "discipline1Code,shares"
    )
    assert out.startswith("DS010101\t50% / 50%")


def test_people_degrees(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(
        monkeypatch,
        FakeResponse(
            200,
            {
                "myInstitutionDegreesAndTitles": {
                    "institution": {"institutionId": "i1", "name": "University"},
                    "professionalTitles": [
                        {"titleKind": "magister", "titleReceivedYear": 2005}
                    ],
                    "academicDegrees": [
                        {
                            "academicDegree": "doktor",
                            "degreeAcceptanceYear": 2010,
                            "discipline": {"code": "DS1", "label": "biology"},
                            "grantingPolishInstitution": {"name": "Other Univ"},
                        }
                    ],
                    "equivalentDegrees": [],
                    "academicTitles": [
                        {
                            "academicTitle": "profesor",
                            "titleAcceptanceYear": 2020,
                            "disciplines": [{"label": "biology"}],
                        }
                    ],
                },
                "otherInstitutionsDegreesAndTitles": [],
            },
        ),
    )
    code, out, _ = run(capsys, "people", "degrees", EMPLOYEE)
    assert code == 0
    assert out.splitlines() == [
        "professional title\tmagister\t2005\t\t\tUniversity",
        "academic degree\tdoktor\t2010\tbiology\tOther Univ\tUniversity",
        "academic title\tprofesor\t2020\tbiology\t\tUniversity",
    ]


@pytest.mark.parametrize(
    ("flags", "path"),
    [
        ((), "/v1.1/employee/{}/employments/forInstitution"),
        (("--all-institutions",), "/v1.1/employee/{}/employments/forAllInstitutions"),
        (("--archive",), "/v1.0/employee/{}/archiveEmployments"),
    ],
)
def test_people_employments(monkeypatch, capsys, token_file, flags, path):
    logged_in(token_file)
    row = {
        "employmentId": "m1",
        "institutionName": "University",
        "fromDate": "2020-01-01",
        "toDate": None,
    }
    body = (
        {"instArchiveEmployments": [], "otherArchiveEmployments": [row], "_links": {}}
        if flags == ("--archive",)
        else [row]
    )
    session = use(monkeypatch, FakeResponse(200, body))
    code, out, _ = run(capsys, "people", "employments", EMPLOYEE, *flags)
    assert code == 0
    assert out == "University\t2020-01-01\t\tm1\n"
    assert session.calls[0]["url"].endswith(path.format(EMPLOYEE))


def test_people_functions(monkeypatch, capsys, token_file):
    logged_in(token_file)
    function = {
        "id": "f1",
        "function": "dean",
        "functionScope": "faculty",
        "functionStartDate": "2024-09-01",
    }
    use(
        monkeypatch,
        FakeResponse(
            200,
            {
                "myInstManagerialFunctions": {
                    "institution": {"name": "University"},
                    "functions": [function],
                },
                "managerialFunctions": [
                    {"institution": {"name": "University"}, "functions": [function]}
                ],
            },
        ),
    )
    code, out, _ = run(capsys, "people", "functions", EMPLOYEE)
    assert out == "University\tdean\tfaculty\t2024-09-01\t\n"


def test_detail_without_rows(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, FakeResponse(200, {"managerialFunctions": []}))
    code, out, err = run(capsys, "people", "functions", EMPLOYEE)
    assert (code, out) == (0, "")
    assert "No managerial functions" in err


# --- projects, patents, arts, dict ---


def test_projects_list_and_get(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(
        monkeypatch,
        page(
            [{"id": "p1", "projectTitle": "Title", "projectNumber": "N1"}],
            key="projectListItems",
        ),
        FakeResponse(200, {"basicInformation": {"projectTitlePl": "Title"}}),
    )
    code, out, _ = run(capsys, "projects", "search", "Tit")
    assert out == "p1\tN1\tTitle\t\t\t\n"
    assert session.calls[0]["params"]["projectTitle"] == "Tit"
    code, out, _ = run(capsys, "projects", "get", "p1")
    assert json.loads(out)["basicInformation"]["projectTitlePl"] == "Title"
    assert session.calls[1]["url"].endswith("/projects-api/projects/project/p1")


def test_projects_filters(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, page([], key="projectListItems"))
    run(capsys, "projects", "count", "--from", "2023-01-01", "--manager-surname", "X")
    assert session.calls[0]["params"] == {
        "implementationDateFrom": "2023-01-01",
        "surnameOfTheProjectManager": "X",
        "page": 0,
        "size": 1,
    }


def test_patents(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(
        monkeypatch,
        page(
            [{"id": "x1", "patentType": "UTILITY_MODEL_TYPE", "productTitle": "T"}],
            key="patentListItems",
        ),
        FakeResponse(404, {"error": {"message": "Obiekt nie został znaleziony."}}),
        FakeResponse(200, {"id": "x1", "patentType": "UTILITY_MODEL_TYPE"}),
    )
    code, out, _ = run(capsys, "patents", "list", "--type", "utility-model")
    assert out.startswith("x1\tUTILITY_MODEL_TYPE\t")
    assert session.calls[0]["params"]["patentType"] == "UTILITY_MODEL_TYPE"
    code, out, _ = run(capsys, "patents", "get", "x1")
    assert json.loads(out)["id"] == "x1"


def test_patent_statements_strip_identity(monkeypatch, capsys, token_file):
    logged_in(token_file)
    statement = {
        "employeeId": "e1",
        "firstName": "Name",
        "lastName": "Surname",
        "peselOrDocumentNumber": PESEL,
        "disciplineLabel": "chemistry",
        "disciplineCode": "DS1",
        "statementDate": "2024-01-01",
    }
    use(monkeypatch, FakeResponse(200, [statement]), FakeResponse(200, []))
    code, out, _ = run(capsys, "patents", "statements", "x1", "-o", "jsonl")
    assert code == 0
    assert PESEL not in out
    assert json.loads(out)["person"] == "employee"

    use(monkeypatch, FakeResponse(200, [statement]), FakeResponse(200, []))
    code, out, _ = run(capsys, "patents", "statements", "x1")
    assert out == "employee\tSurname\tName\tchemistry\tDS1\t2024-01-01\te1\n"


def test_arts(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(
        monkeypatch,
        FakeResponse(
            200,
            {
                "content": [
                    {
                        "achievementId": "a1",
                        "title": "Concert",
                        "authors": [{"name": "Jan", "surname": "Nowak"}],
                    }
                ],
                "pageable": {"pageNumber": 0, "pageSize": 30},
                "total": 1,
            },
        ),
        FakeResponse(200, {"achievementId": "a1"}),
    )
    code, out, _ = run(capsys, "arts", "list", "--year", "2024", "--status", "correct")
    assert out == "a1\tConcert\t\t\t\tJan Nowak\n"
    assert session.calls[0]["params"]["achievementYear"] == 2024
    assert session.calls[0]["params"]["status"] == "CORRECT"
    run(capsys, "arts", "get", "a1")
    assert session.calls[1]["url"].endswith("/arts-api/v1.1/achievement/a1")


def test_dict_disciplines(monkeypatch, capsys, token_file):
    logged_in(token_file, None)  # no institution needed
    data = [
        {"code": "DS010101", "label": "agronomia", "domain": {"label": "rolnicze"}},
        {"code": "DS020101", "label": "informatyka", "domain": {"label": "ścisłe"}},
    ]
    session = use(monkeypatch, FakeResponse(200, data))
    code, out, _ = run(
        capsys, "dict", "disciplines", "--search", "INFORM", "--classification", "new"
    )
    assert code == 0
    assert out.startswith("DS020101\tinformatyka\tścisłe")
    assert session.calls[0]["params"] == {"classificationType": "NEW"}


# --- api ---


def test_api_get(monkeypatch, capsys, token_file):
    logged_in(token_file)
    record = {"employeeId": "e1", "pesel": PESEL}
    session = use(monkeypatch, FakeResponse(200, record))
    code, out, _ = run(
        capsys, "api", "get", "employees-api/x", "-p", "a=1", "-p", "a=2"
    )
    assert code == 0
    assert json.loads(out) == record
    assert session.calls[0]["params"] == {"a": ["1", "2"]}
    assert session.calls[0]["headers"]["institution"] == INSTITUTION

    use(monkeypatch, FakeResponse(200, record))
    code, out, _ = run(
        capsys,
        "api",
        "get",
        "--strip-identity",
        "https://polon2.opi.org.pl/employees-api/x",
    )
    assert json.loads(out) == {"employeeId": "e1"}


def test_api_get_wrong_url(capsys, token_file):
    logged_in(token_file)
    code, _, err = run(capsys, "api", "get", "https://example.com/x")
    assert code == 2
    assert "is not a URL of the prod API" in err


def test_api_get_without_institution(monkeypatch, capsys, token_file):
    logged_in(token_file, None)
    use(monkeypatch)
    assert run(capsys, "api", "get", "employees-api/x")[0] == 2

    session = use(monkeypatch, FakeResponse(200, {"roles": []}))
    code, _, _ = run(
        capsys, "api", "get", "--no-institution", "users-api/currentuser/permissions"
    )
    assert code == 0
    assert "institution" not in session.calls[0]["headers"]


def test_api_get_paginate(monkeypatch, capsys, token_file):
    logged_in(token_file)
    session = use(monkeypatch, page(PEOPLE[:2], 0, 2))
    code, out, _ = run(
        capsys,
        "api",
        "get",
        "employees-api/v2.0/employees/find",
        "--paginate",
        "--strip-identity",
        "-o",
        "jsonl",
        "-p",
        "surname=S",
    )
    assert code == 0
    lines = [json.loads(x) for x in out.splitlines()]
    assert [x["employeeId"] for x in lines] == ["e1", "e2"]
    assert PESEL not in out
    assert session.calls[0]["params"] == {"surname": "S", "page": 0, "size": 100}


def test_api_modules(capsys):
    code, out, _ = run(capsys, "api", "modules")
    assert code == 0
    assert (
        "employees-api\tEmployees (pracownicy)\t"
        "https://polon2.opi.org.pl/employees-api/v3/api-docs"
    ) in out
    code, out, _ = run(capsys, "--env", "demo", "api", "modules", "-o", "json")
    assert "polon2-demo.opi.org.pl" in json.loads(out)[0]["openapi"]


# --- 0.1.x commands ---


def test_legacy_commands_still_work_with_a_warning(monkeypatch, capsys, token_file):
    logged_in(token_file)
    use(monkeypatch, page(PEOPLE[:1], 0, 1234))
    code, out, err = run(capsys, "count", "employees")
    assert (code, out) == (0, "1234\n")
    assert "use `polon2 people count`" in err

    use(monkeypatch, FakeResponse(200, {"a": 1}))
    code, out, err = run(capsys, "get", "employees-api/x")
    assert json.loads(out) == {"a": 1}
    assert "use `polon2 api get`" in err

    code, _, err = run(capsys, "logout")
    assert code == 0
    assert not token_file.exists()

    code, out, _ = run(capsys, "--help")
    assert "  count" not in out and "  login" not in out


def test_token_file_from_0_1_is_read(monkeypatch, capsys, token_file):
    """0.1.x wrote exactly this structure."""
    token_file.parent.mkdir(parents=True)
    future = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    token_file.write_text(
        json.dumps(
            {
                "token": {
                    "access_token": tok("access-old"),
                    "refresh_token": tok("refresh-old"),
                    "expires_at": future,
                    "refresh_expires_at": None,
                    "environment": "prod",
                },
                "institution": INSTITUTION,
            }
        )
    )
    session = use(monkeypatch, page([], 0, 5))
    assert run(capsys, "people", "count") == (0, "5\n", "")
    assert session.calls[0]["headers"]["Authorization"] == "Bearer " + tok("access-old")
