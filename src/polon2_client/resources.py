"""Listing endpoints of POL-on 2 modules known to this package.

Paths come from the public OpenAPI specifications of the modules
(``https://polon2.opi.org.pl/<module>-api/v3/api-docs``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Resource:
    """A paged listing endpoint returning records of one kind."""

    #: Short name used by :meth:`PolonClient.records` and the CLI.
    name: str
    #: Path relative to the API base URL.
    path: str
    #: Keys of the record identifier, tried in order.
    id_keys: tuple[str, ...]
    #: Extra query parameters sent with every page.
    params: dict[str, Any] = field(default_factory=dict)
    #: ``True`` if the endpoint was checked against the production API.
    verified: bool = False
    description: str = ""

    def record_id(self, record: Any) -> str | None:
        """Identifier of ``record`` (first non-empty of :attr:`id_keys`)."""
        if not isinstance(record, dict):
            return None
        for key in self.id_keys:
            value = record.get(key)
            if value not in (None, ""):
                return str(value)
        return None


#: Employees of the institution (employees-api). **Verified on production**
#: (HTTP 200, ``page``/``size`` paging, ``content`` + ``page``).
EMPLOYEES = Resource(
    "employees",
    "employees-api/v2.0/employees/find",
    ("employeeId",),
    verified=True,
    description="Employees (employees-api)",
)

#: Research projects (projects-api). **Verified on production** (HTTP 200,
#: HAL ``_embedded.projectListItems`` + ``page``; records have ``id``).
PROJECTS = Resource(
    "projects",
    "projects-api/projects/v2",
    ("projectId", "id", "uuid"),
    verified=True,
    description="Research projects (projects-api)",
)

#: Patents, utility models and plant breeders' rights (patents-api).
#: **Verified on production** (HTTP 200, HAL ``_embedded.patentListItems``
#: + ``page``; records have ``id`` and ``patentType``).
PATENTS = Resource(
    "patents",
    "patents-api/patents",
    ("id",),
    verified=True,
    description="Patents (patents-api)",
)

#: Artistic achievements (arts-api). **Verified on production** (HTTP 200,
#: ``content`` + ``total`` + ``pageable``).
ARTISTIC_ACHIEVEMENTS = Resource(
    "artistic-achievements",
    "arts-api/v1.0/artisticAchievements/find",
    ("achievementId",),
    verified=True,
    description="Artistic achievements (arts-api)",
)

#: ``patentType`` of a patents-api record → path of its detail endpoint.
PATENT_TYPES: dict[str, str] = {
    "INVENTION_TYPE": "patents-api/patents/invention",
    "UTILITY_MODEL_TYPE": "patents-api/patents/utility-model",
    "PLANT_TYPE": "patents-api/patents/plant",
}

#: All known resources by :attr:`Resource.name`.
RESOURCES: dict[str, Resource] = {
    r.name: r for r in (EMPLOYEES, PROJECTS, PATENTS, ARTISTIC_ACHIEVEMENTS)
}


def get_resource(resource: str | Resource) -> Resource:
    """Return a :class:`Resource` given its name (or the resource itself)."""
    if isinstance(resource, Resource):
        return resource
    try:
        return RESOURCES[resource]
    except KeyError:
        raise ValueError(
            f"Unknown POL-on resource {resource!r}; known: {', '.join(RESOURCES)}"
        ) from None
