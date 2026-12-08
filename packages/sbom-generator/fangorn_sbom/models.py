"""Pydantic models for the subset of CycloneDX 1.6 that Fangorn emits.

These exist so the generator cannot emit a structurally invalid BOM: the shapes
that CycloneDX is fussy about — `licenses[]` entries, hyphenated `bom-ref` — are
encoded once here rather than re-spelled as raw dicts at every emit site.

Serialize with `Bom.to_json()`, which applies aliases and drops unset fields;
CycloneDX rejects explicit nulls in most positions.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field

SPEC_VERSION = "1.6"


class _CycloneDXModel(BaseModel):
    """Base with the alias behaviour every CycloneDX model needs."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")


class Property(_CycloneDXModel):
    """A `name`/`value` annotation. Fangorn keys are prefixed `fangorn:`."""

    name: str
    value: str


class Hash(_CycloneDXModel):
    """A content hash over the distributed artifact."""

    alg: str
    content: str


class ExternalReference(_CycloneDXModel):
    """A pointer to where the component came from."""

    type: str
    url: str


class License(_CycloneDXModel):
    """Either a valid SPDX id or free-text name — never both.

    CycloneDX validates `id` against the SPDX list, so an unrecognized value
    must be carried as `name` or the BOM fails strict validation.
    """

    id: str | None = None
    name: str | None = None


class LicenseChoice(_CycloneDXModel):
    """One `licenses[]` entry: a single license, or a compound expression.

    `expression` carries SPDX compound syntax (`Apache-2.0 OR MIT`); it is
    mutually exclusive with `license`.
    """

    license: License | None = None
    expression: str | None = None


class Component(_CycloneDXModel):
    """A single inventoried artifact."""

    type: str
    name: str
    version: str
    bom_ref: str | None = Field(default=None, alias="bom-ref")
    purl: str | None = None
    description: str | None = None
    licenses: list[LicenseChoice] | None = None
    hashes: list[Hash] | None = None
    external_references: list[ExternalReference] | None = Field(
        default=None, alias="externalReferences"
    )
    properties: list[Property] | None = None

    @property
    def key(self) -> str:
        """Identity used to de-duplicate across sub-BOMs.

        Prefer the purl — it is the only globally stable identifier here, since
        `cyclonedx-py` emits positional refs like `requirements-L1`.
        """
        return self.purl or f"{self.name}@{self.version}"


class Dependency(_CycloneDXModel):
    """One edge set in the dependency graph."""

    ref: str
    depends_on: list[str] = Field(default_factory=list, alias="dependsOn")


class Metadata(_CycloneDXModel):
    """BOM-level provenance."""

    timestamp: str
    component: Component
    properties: list[Property] | None = None


class Bom(_CycloneDXModel):
    """A complete CycloneDX document."""

    bom_format: str = Field(default="CycloneDX", alias="bomFormat")
    spec_version: str = Field(default=SPEC_VERSION, alias="specVersion")
    version: int = 1
    metadata: Metadata
    components: list[Component] = Field(default_factory=list)
    dependencies: list[Dependency] | None = None

    def to_json(self) -> str:
        """Render canonical JSON: aliased keys, no nulls, trailing newline."""
        payload = self.model_dump(by_alias=True, exclude_none=True)
        return json.dumps(payload, indent=2) + "\n"


def application(
    name: str,
    version: str,
    description: str | None = None,
) -> Component:
    """Build the `metadata.component` entry describing what the BOM covers."""
    return Component(
        type="application",
        name=name,
        version=version,
        bom_ref=name,
        description=description,
    )


def metadata(
    name: str,
    version: str,
    commit: str,
    timestamp: str,
    description: str | None = None,
) -> Metadata:
    """Build BOM metadata stamped with the commit it was generated from."""
    return Metadata(
        timestamp=timestamp,
        component=application(name, version, description),
        properties=[Property(name="fangorn:commit", value=commit)],
    )
