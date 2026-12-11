from polon2_client import strip_identity_data

PESEL = "4405140" + "1359"


def test_strips_employee_pesel_and_document_number():
    record = {
        "employeeId": "e-1",
        "name": "Jan",
        "surname": "Kowalski",
        "birthYear": 1944,
        "pesel": PESEL,
        "number": "ABC" + "123456",
        "documentType": "ID_CARD",
        "documentCountry": "PL",
    }
    assert strip_identity_data(record) == {
        "employeeId": "e-1",
        "name": "Jan",
        "surname": "Kowalski",
        "birthYear": 1944,
        "documentType": "ID_CARD",
        "documentCountry": "PL",
    }
    # The input is not modified.
    assert record["pesel"] == PESEL


def test_strips_at_every_nesting_level():
    record = {
        "achievementId": "a-1",
        "authors": [
            {"authorId": "x", "pesel": PESEL, "documentNumber": "D" + "1"},
            {"authorId": "y", "authorPesel": PESEL},
        ],
        "statement": {"peselOrDocumentNumber": PESEL, "peselList": [PESEL]},
        "document": {"identificationDocumentNumber": "P" + "9", "country": "PL"},
        "documentList": [{"number": "Z" + "1"}],
    }
    result = strip_identity_data(record)
    assert PESEL not in str(result)
    assert result == {
        "achievementId": "a-1",
        "authors": [{"authorId": "x"}, {"authorId": "y"}],
        "statement": {},
        "document": {"country": "PL"},
    }


def test_number_without_document_type_is_kept():
    record = {"page": {"number": 3, "size": 20}, "number": "contract-no"}
    assert strip_identity_data(record) == record


def test_scalars_and_lists():
    assert strip_identity_data(None) is None
    assert strip_identity_data([1, {"pesel": PESEL}]) == [1, {}]
