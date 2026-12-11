"""Removing national ID (PESEL) and identity document numbers from POL-on data.

POL-on returns PESEL numbers and identity document numbers of employees,
authors and creators. Most applications do not need them — people can be
matched by their POL-on identifier, ORCID, name and birth year — and
keeping them only makes a data leak worse (GDPR data minimisation).
:func:`strip_identity_data` removes them from a JSON structure **before**
you store it, at every nesting level.

Removed keys (names taken from the OpenAPI specifications of POL-on modules):

- ``pesel`` — PESEL of an employee / author / creator (employees-api,
  patents-api, arts-api),
- ``peselList`` — list of PESEL numbers (employees-api, arts-api),
- ``authorPesel`` — PESEL of the author of an achievement (arts-api),
- ``peselOrDocumentNumber`` — PESEL or document number (patents-api),
- ``documentNumber``, ``identificationDocumentNumber`` — ID card,
  passport, residence card number etc.,
- ``documentList`` — list of identity documents (with numbers),
- ``number`` — **only** in an object that also has ``documentType``:
  this is how employees-api (``EmployeeDataResource``) gives the document
  number, and for ``documentType = PESEL`` the PESEL itself. Elsewhere
  ``number`` is an ordinary field (e.g. a page number) and is kept.

The document type (``documentType``) and issuing country
(``documentCountry``) are kept — without the number they do not identify
a person.
"""

from typing import Any

#: Keys removed wherever they appear.
IDENTITY_KEYS = frozenset(
    {
        "pesel",
        "peselList",
        "authorPesel",
        "peselOrDocumentNumber",
        "documentNumber",
        "identificationDocumentNumber",
        "documentList",
    }
)

#: Key removed only next to :data:`DOCUMENT_TYPE_KEY` (see module docstring).
DOCUMENT_NUMBER_KEY = "number"
DOCUMENT_TYPE_KEY = "documentType"


def strip_identity_data(data: Any) -> Any:
    """Return a copy of ``data`` without PESEL and identity document numbers.

    Works on any JSON-like structure (dicts, lists, scalars); the input is
    not modified.
    """
    if isinstance(data, list):
        return [strip_identity_data(x) for x in data]
    if not isinstance(data, dict):
        return data
    is_document = DOCUMENT_TYPE_KEY in data
    return {
        key: strip_identity_data(value)
        for key, value in data.items()
        if key not in IDENTITY_KEYS and not (is_document and key == DOCUMENT_NUMBER_KEY)
    }
