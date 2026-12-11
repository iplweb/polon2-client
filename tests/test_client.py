from datetime import UTC, datetime, timedelta

import pytest

from polon2_client import (
    EMPLOYEES,
    PATENTS,
    RESOURCES,
    Institution,
    PolonClient,
    PolonConnectionError,
    PolonFormatError,
    PolonHTTPError,
    PolonPermissionError,
    PolonReloginRequired,
    Token,
    parse_page,
)

from .fakes import FakeResponse, FakeSession, network_error, tok, token_response

INSTITUTION = "00000000-0000-4000-0000-000000000001"


def _client(session, **kw):
    kw.setdefault("institution", INSTITUTION)
    return PolonClient(tok("refresh-0"), session=session, **kw)


def _valid_token(name="old", environment="prod"):
    return Token(
        tok("access-" + name),
        tok("refresh-0"),
        datetime.now(UTC) + timedelta(minutes=10),
        None,
        environment,
    )


def test_get_headers_and_refresh_on_first_request():
    saved = []
    s = FakeSession(token_response(), FakeResponse(200, {"ok": True}))
    c = _client(s, on_token_refresh=saved.append)

    assert c.main_institution() == {"ok": True}

    (api,) = s.api_calls
    assert api["url"] == (
        "https://polon2.opi.org.pl/employees-api/v1.0/getMainInstitution"
    )
    assert api["headers"]["Authorization"] == "Bearer " + tok("access-1")
    assert api["headers"]["institution"] == INSTITUTION
    assert api["headers"]["User-Agent"].startswith("polon2-client/")
    assert api["timeout"]
    assert [t.refresh_token for t in saved] == [tok("refresh-1")]
    assert c.token.access_token == tok("access-1")


def test_valid_token_is_used_without_refresh():
    s = FakeSession(FakeResponse(200, {"ok": 1}))
    c = PolonClient(_valid_token(), institution=INSTITUTION, session=s)
    assert c.get("x") == {"ok": 1}
    assert not s.token_calls


def test_demo_environment_from_token():
    s = FakeSession(FakeResponse(200, {}))
    c = PolonClient(_valid_token(environment="demo"), institution="i", session=s)
    c.get("x")
    assert s.calls[0]["url"] == "https://polon2-demo.opi.org.pl/x"


def test_token_environment_mismatch():
    with pytest.raises(ValueError, match="issued for"):
        PolonClient(_valid_token(environment="demo"), environment="prod")


def test_401_refreshes_and_retries():
    saved = []
    s = FakeSession(
        FakeResponse(401, {"error": "unauthorized"}),
        token_response("2"),
        FakeResponse(200, {"ok": 1}),
    )
    c = PolonClient(
        _valid_token(),
        institution=INSTITUTION,
        on_token_refresh=saved.append,
        session=s,
    )

    assert c.get("employees-api/x") == {"ok": 1}
    first, second = s.api_calls
    assert first["headers"]["Authorization"] == "Bearer " + tok("access-old")
    assert second["headers"]["Authorization"] == "Bearer " + tok("access-2")
    assert len(s.token_calls) == 1
    assert [t.refresh_token for t in saved] == [tok("refresh-2")]
    assert c.refresh_token == tok("refresh-2")


def test_401_after_refresh_is_permission_error():
    s = FakeSession(
        token_response(),
        FakeResponse(401, {}),
        token_response("2"),
        FakeResponse(401, {}),
    )
    with pytest.raises(PolonPermissionError):
        _client(s).get("employees-api/x")


def test_403():
    s = FakeSession(token_response(), FakeResponse(403, {"error": "forbidden"}))
    with pytest.raises(PolonPermissionError) as e:
        _client(s).get("patents-api/patents")
    assert e.value.status_code == 403


def test_expired_refresh_token():
    s = FakeSession(FakeResponse(400, {"error": "invalid_grant"}))
    with pytest.raises(PolonReloginRequired):
        _client(s).get("x")


def test_institution_required():
    s = FakeSession(token_response())
    with pytest.raises(ValueError, match="institution"):
        _client(s, institution=None).get("employees-api/x")


def test_network_error():
    s = FakeSession(token_response(), network_error())
    with pytest.raises(PolonConnectionError):
        _client(s).get("employees-api/x")


def test_non_json_response():
    s = FakeSession(token_response(), FakeResponse(200, None, text="<html>"))
    with pytest.raises(PolonFormatError):
        _client(s).get("x")


def test_institutions_without_institution_header():
    s = FakeSession(
        token_response(),
        FakeResponse(
            200,
            {
                "_embedded": {
                    "institutionDataResources": [
                        {"institutionId": INSTITUTION, "name": "Test University"},
                        {"name": "no id"},
                    ]
                }
            },
        ),
    )
    assert _client(s, institution=None).institutions() == [
        Institution(INSTITUTION, "Test University")
    ]
    (api,) = s.api_calls
    assert "institution" not in api["headers"]
    assert api["url"].endswith("users-api/auth/institutionsWhereUserHasActiveRoles")


def test_institutions_content_format():
    """Production (Accept: application/json) returns the list in ``content``."""
    s = FakeSession(
        token_response(),
        FakeResponse(
            200,
            {
                "content": [
                    {"institutionId": INSTITUTION, "name": "Test University"},
                    {"institutionId": "other-uuid", "name": "Other University"},
                ],
                "fallbackType": None,
                "fullType": None,
            },
        ),
    )
    assert _client(s, institution=None).institutions() == [
        Institution(INSTITUTION, "Test University"),
        Institution("other-uuid", "Other University"),
    ]


def test_permissions_without_institution_header():
    s = FakeSession(token_response(), FakeResponse(200, {"roles": []}))
    assert _client(s, institution=None).permissions() == {"roles": []}
    assert s.api_calls[0]["url"].endswith("users-api/currentuser/permissions")


def _page(items, number, total_pages, total=5):
    return FakeResponse(
        200,
        {
            "content": items,
            "page": {
                "size": 2,
                "number": number,
                "totalPages": total_pages,
                "totalElements": total,
            },
        },
    )


def test_paginate_until_last_page():
    s = FakeSession(
        token_response(),
        _page([{"id": 1}, {"id": 2}], 0, 3),
        _page([{"id": 3}, {"id": 4}], 1, 3),
        _page([{"id": 5}], 2, 3),
    )
    pages = list(
        _client(s).paginate("employees-api/v2.0/employees/find", {"a": 1}, page_size=2)
    )

    assert [len(p.items) for p in pages] == [2, 2, 1]
    assert [p.number for p in pages] == [0, 1, 2]
    assert [c["params"] for c in s.api_calls] == [
        {"a": 1, "page": 0, "size": 2},
        {"a": 1, "page": 1, "size": 2},
        {"a": 1, "page": 2, "size": 2},
    ]
    # One token for the whole paging.
    assert len(s.token_calls) == 1


def test_paginate_without_total_stops_on_short_page():
    s = FakeSession(token_response(), FakeResponse(200, [{"id": 1}, {"id": 2}]))
    # A bare list = one page.
    assert len(list(_client(s).paginate("x", page_size=2))) == 1


def test_paginate_stops_on_empty_page():
    s = FakeSession(
        token_response(),
        FakeResponse(200, {"content": [{"id": 1}, {"id": 2}]}),
        FakeResponse(200, {"content": []}),
    )
    assert [len(p.items) for p in _client(s).paginate("x", page_size=2)] == [2, 0]


def test_employees_iterates_records():
    s = FakeSession(
        token_response(),
        _page([{"employeeId": "e1"}, {"employeeId": "e2"}], 0, 2, 3),
        _page([{"employeeId": "e3"}], 1, 2, 3),
    )
    ids = [EMPLOYEES.record_id(r) for r in _client(s).employees(page_size=2)]
    assert ids == ["e1", "e2", "e3"]
    assert s.api_calls[0]["url"].endswith("/employees-api/v2.0/employees/find")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("projects", "/projects-api/projects/v2"),
        ("patents", "/patents-api/patents"),
        ("artistic_achievements", "/arts-api/v1.0/artisticAchievements/find"),
    ],
)
def test_resource_methods_paths(method, path):
    s = FakeSession(token_response(), FakeResponse(200, {"page": {"totalPages": 0}}))
    assert list(getattr(_client(s), method)()) == []
    assert s.api_calls[0]["url"].endswith(path)


def test_count_uses_one_record_page():
    s = FakeSession(token_response(), _page([{"employeeId": "e1"}], 0, 1234, 1234))
    assert _client(s).count(EMPLOYEES) == 1234
    assert s.api_calls[0]["params"] == {"page": 0, "size": 1}


def test_records_by_name_and_record_id():
    s = FakeSession(
        token_response(),
        FakeResponse(
            200,
            {
                "_embedded": {"patentListItems": [{"id": "p1"}, {"title": "x"}]},
                "page": {"totalPages": 1},
            },
        ),
    )
    ids = [PATENTS.record_id(r) for r in _client(s).records("patents")]
    assert ids == ["p1", None]
    assert set(RESOURCES) == {
        "employees",
        "projects",
        "patents",
        "artistic-achievements",
    }
    assert all(r.verified for r in RESOURCES.values())


def test_parse_page_formats():
    hal = {
        "_embedded": {"patentListItems": [{"id": "p1"}]},
        "page": {"totalPages": 4, "totalElements": 31},
    }
    assert parse_page(hal) == ([{"id": "p1"}], 4, 31)

    arts = {
        "content": [{"achievementId": "a"}],
        "total": 41,
        "pageable": {"pageSize": 20},
    }
    assert parse_page(arts) == ([{"achievementId": "a"}], 3, 41)

    empty_hal = {"page": {"totalPages": 0, "totalElements": 0}}
    assert parse_page(empty_hal) == ([], 0, 0)

    with pytest.raises(PolonFormatError):
        parse_page({"something": "else"})
    with pytest.raises(PolonFormatError):
        parse_page({"_embedded": {"a": [], "b": []}})
    with pytest.raises(PolonFormatError):
        parse_page("text")


def test_listing_methods_accept_filters():
    s = FakeSession(token_response(), FakeResponse(200, {"page": {"totalPages": 0}}))
    assert list(_client(s).employees({"surname": "Nowak"}, page_size=5)) == []
    assert s.api_calls[0]["params"] == {"surname": "Nowak", "page": 0, "size": 5}


EMPLOYEE = "00000000-0000-4000-8000-0000000000e1"


@pytest.mark.parametrize(
    ("call", "path", "with_institution"),
    [
        (lambda c: c.current_user(), "/users-api/currentuser/basicdata", False),
        (
            lambda c: c.employee(EMPLOYEE),
            f"/employees-api/v2.1/employee/{EMPLOYEE}/details",
            True,
        ),
        (
            lambda c: c.employments(EMPLOYEE),
            f"/employees-api/v1.1/employee/{EMPLOYEE}/employments/forInstitution",
            True,
        ),
        (
            lambda c: c.employments(EMPLOYEE, all_institutions=True),
            f"/employees-api/v1.1/employee/{EMPLOYEE}/employments/forAllInstitutions",
            True,
        ),
        (
            lambda c: c.archive_employments(EMPLOYEE),
            f"/employees-api/v1.0/employee/{EMPLOYEE}/archiveEmployments",
            True,
        ),
        (
            lambda c: c.degrees_and_titles(EMPLOYEE),
            f"/employees-api/v2.0/employee/{EMPLOYEE}/allDegreesAndTitles",
            True,
        ),
        (
            lambda c: c.discipline_statements(EMPLOYEE),
            f"/employees-api/v1.1/employee/{EMPLOYEE}/actualDisciplineStatements",
            True,
        ),
        (
            lambda c: c.discipline_statements(EMPLOYEE, archive=True),
            f"/employees-api/v1.1/employee/{EMPLOYEE}/archiveDisciplineStatements",
            True,
        ),
        (
            lambda c: c.managerial_functions(EMPLOYEE, archive=True),
            f"/employees-api/v3.0/employee/{EMPLOYEE}/managerialFunction/archive",
            True,
        ),
        (lambda c: c.project("p1"), "/projects-api/projects/project/p1", True),
        (
            lambda c: c.patent("x1", "UTILITY_MODEL_TYPE"),
            "/patents-api/patents/utility-model/x1",
            True,
        ),
        (lambda c: c.artistic_achievement("a1"), "/arts-api/v1.1/achievement/a1", True),
    ],
)
def test_single_record_methods(call, path, with_institution):
    s = FakeSession(token_response(), FakeResponse(200, {"ok": 1}))
    assert call(_client(s)) == {"ok": 1}
    (api,) = s.api_calls
    assert api["method"] == "GET"
    assert api["url"] == "https://polon2.opi.org.pl" + path
    assert ("institution" in api["headers"]) is with_institution


def test_record_id_is_one_path_segment():
    s = FakeSession(token_response(), FakeResponse(200, {}))
    _client(s).project("../../users-api/x")
    assert s.api_calls[0]["url"].endswith("/projects/project/..%2F..%2Fusers-api%2Fx")
    with pytest.raises(ValueError):
        _client(FakeSession()).project("  ")


def test_patent_detects_type():
    not_found = FakeResponse(404, {"status": 404})
    s = FakeSession(token_response(), not_found, FakeResponse(200, {"id": "x1"}))
    assert _client(s).patent("x1") == {"id": "x1"}
    assert [c["url"].rsplit("/", 2)[-2] for c in s.api_calls] == [
        "invention",
        "utility-model",
    ]

    s = FakeSession(token_response(), not_found, not_found, not_found)
    with pytest.raises(PolonHTTPError) as e:
        _client(s).patent("x1")
    assert e.value.status_code == 404

    s = FakeSession(token_response(), FakeResponse(403, {}))
    with pytest.raises(PolonPermissionError):
        _client(s).patent("x1")

    with pytest.raises(ValueError):
        _client(FakeSession()).patent("x1", "NOPE")


def test_patent_statements_joins_employees_and_phd_students():
    s = FakeSession(
        token_response(),
        FakeResponse(200, [{"employeeId": "e1"}]),
        FakeResponse(200, [{"phdStudentId": "d1"}]),
    )
    assert _client(s).patent_statements("x1") == [
        {"employeeId": "e1"},
        {"phdStudentId": "d1"},
    ]
    assert s.api_calls[1]["url"].endswith("/patents-api/statement/x1/phdStudent")

    s = FakeSession(token_response(), FakeResponse(200, {"oops": 1}))
    with pytest.raises(PolonFormatError):
        _client(s).patent_statements("x1")


def test_disciplines_dictionary():
    s = FakeSession(token_response(), FakeResponse(200, [{"code": "DS010101"}]))
    assert _client(s).disciplines("NEW") == [{"code": "DS010101"}]
    (api,) = s.api_calls
    assert api["params"] == {"classificationType": "NEW"}
    assert "institution" not in api["headers"]

    s = FakeSession(token_response(), FakeResponse(200, {}))
    with pytest.raises(PolonFormatError):
        _client(s).disciplines()
