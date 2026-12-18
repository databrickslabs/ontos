"""Validated, non-executable inputs and outputs for Knowledge publication planning."""

from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_serializer,
    model_validator,
)

EntityType = Literal["asset", "data_product", "data_contract", "ontology_concept", "data_domain"]
NativeField = Literal[
    "display_name", "description", "body", "synonyms", "owner_ids", "state", "domain"
]


class PublicationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class SourceRef(PublicationModel):
    entity_type: EntityType
    entity_id: str = Field(min_length=1)

    @property
    def key(self) -> str:
        return f"{self.entity_type}:{self.entity_id}"


class SourceSnapshot(PublicationModel):
    ref: SourceRef
    name: str
    version: str = Field(min_length=1)
    attributes: dict[str, JsonValue] = Field(default_factory=dict)


class Destination(PublicationModel):
    account_id: str = Field(min_length=1)
    domain: str = Field(min_length=1)


class FieldRule(PublicationModel):
    source: str | None = None
    fallback: list[str] = Field(default_factory=list)
    value: JsonValue = None
    mode: Literal["resolve", "clear", "preserve", "omit"] = "resolve"
    format: str | None = None
    aggregation: Literal["first", "join", "unique"] = "first"
    separator: str = "\n"

    @field_validator("format")
    @classmethod
    def safe_format(cls, value: str | None) -> str | None:
        if value is not None and any(c in value.replace("{value}", "") for c in "{}"):
            raise ValueError("Only literal text and {value} are supported")
        return value

    @model_serializer(mode="wrap")
    def serialize_rule(self, handler):
        payload = handler(self)
        if "value" not in self.model_fields_set:
            payload.pop("value", None)
        return payload

    @model_validator(mode="after")
    def unambiguous_rule(self) -> "FieldRule":
        if "value" in self.model_fields_set and (self.source or self.fallback):
            raise ValueError("Choose either a custom value or source mappings")
        return self


class BodySection(PublicationModel):
    title: str = Field(min_length=1)
    rule: FieldRule

    @field_validator("title")
    @classmethod
    def single_line(cls, value: str) -> str:
        if "\n" in value or "\r" in value:
            raise ValueError("Section titles must be a single line")
        return value


class PublicationLink(PublicationModel):
    category: Literal["SOURCE", "RELATED_ASSETS"]
    target_type: Literal[
        "external_url",
        "page",
        "table",
        "dashboard",
        "genie_space",
        "notebook",
        "app",
        "query",
        "user",
    ]
    target: str = Field(min_length=1)
    asset_scope_id: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def safe_target(self) -> "PublicationLink":
        if any(ord(c) < 33 or ord(c) == 127 for c in self.target) or "\\" in self.target:
            raise ValueError("Link targets must not contain whitespace or control characters")
        parsed = urlsplit(self.target)
        if self.target_type == "external_url" or parsed.scheme or parsed.netloc:
            if (
                parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
            ):
                raise ValueError("URL targets require HTTPS, a host, and no credentials")
            try:
                _ = parsed.port
            except ValueError as exc:
                raise ValueError("Invalid URL port") from exc
        elif self.target.startswith(("/", ".")) or ".." in self.target.split("/"):
            raise ValueError("Use a stable resource identity, not a relative URL")
        return self


class RelationRule(PublicationModel):
    predicates: list[str] = Field(min_length=1)
    depth: int = Field(default=1, ge=1, le=10)
    max_items: int = Field(default=100, ge=1, le=1000)
    missing: Literal["omit", "external_url", "review_candidate"] = "omit"


class RelationEdge(PublicationModel):
    source: SourceRef
    target: SourceRef
    predicate: str = Field(min_length=1)


class AdoptionMapping(PublicationModel):
    source: SourceRef
    field: str = Field(min_length=1)
    remote_field: NativeField

    @field_validator("field")
    @classmethod
    def nonblank_field(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Adoption requires a named source field")
        return value


class PublicationConfig(PublicationModel):
    preset: Literal["concept", "product", "combined", "custom"] = "custom"
    template_id: str | None = Field(default=None, min_length=1, max_length=128)
    destination: Destination
    sources: list[SourceRef] = Field(min_length=1)
    fields: dict[NativeField, FieldRule] = Field(default_factory=dict)
    body_sections: list[BodySection] = Field(default_factory=list)
    links: list[PublicationLink] = Field(default_factory=list)
    grouping: Literal["individual", "combined"] = "individual"
    delivery_modes: list[Literal["direct", "indirect", "manual"]] = Field(
        default_factory=lambda: ["direct"], min_length=1
    )
    operation: Literal["create_or_update", "unpublish", "unlink", "delete", "adopt"] = (
        "create_or_update"
    )
    relation_rules: list[RelationRule] = Field(default_factory=list)
    adoption_target: AdoptionMapping | None = None

    @field_validator("sources")
    @classmethod
    def distinct_sources(cls, value: list[SourceRef]) -> list[SourceRef]:
        if len({ref.key for ref in value}) != len(value):
            raise ValueError("Sources must be distinct")
        return value

    @model_validator(mode="after")
    def selected_adoption_target(self) -> "PublicationConfig":
        if self.adoption_target is not None and self.adoption_target.source not in self.sources:
            raise ValueError("Adoption target must belong to the selected sources")
        if self.operation == "adopt":
            if self.adoption_target is None:
                raise ValueError("Adoption requires an explicit source-field target")
            rule = self.fields.get(self.adoption_target.remote_field)
            if rule is None or rule.mode != "resolve":
                raise ValueError("Adoption remote field must have a resolving field rule")
            if (
                "value" not in rule.model_fields_set
                or rule.value is None
                or rule.format is not None
            ):
                raise ValueError("Adoption requires the explicit unformatted remote value")
        return self


class CompositionIssue(PublicationModel):
    code: str
    field: str
    message: str
    blocking: bool = True


class CompositionPlan(PublicationModel):
    page: dict[str, JsonValue]
    update_mask: list[str]
    links: list[PublicationLink]
    provenance: dict[str, JsonValue]
    ignored_candidates: dict[str, list[JsonValue]]
    issues: list[CompositionIssue]
    source_versions: dict[str, str]
    config_hash: str
    plan_hash: str


class PublicationConfirm(PublicationModel):
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    acknowledge_audience: Literal[True]
    reviewed_llm: Literal[True]
    acknowledge_nonatomic_update: bool = False


class PublicationQueue(PublicationModel):
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class PublicationResolution(PublicationModel):
    field: NativeField
    action: Literal["keep_external", "restore", "adopt"]
    target_source: SourceRef | None = None
    target_field: str | None = Field(default=None, min_length=1)
