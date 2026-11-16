from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    """Base for everything crossing the API boundary: camelCase on the wire.

    Subclass names become OpenAPI schema names, which the app's generated client
    references, so they must match the names in openapi.yaml."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class DataList[T](ApiModel):
    data: list[T]


class Page[T](ApiModel):
    data: list[T]
    next_cursor: str | None = None


class ErrorInfo(ApiModel):
    code: str
    message: str
    details: dict[str, object] | None = None


# Named `Error` to match openapi.yaml: the app's generated TS types refer to
# components["schemas"]["Error"], so schema names are part of the contract.
class Error(ApiModel):
    error: ErrorInfo
