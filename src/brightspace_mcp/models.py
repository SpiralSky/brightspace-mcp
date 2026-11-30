"""Brightspace classlist wire contract; withheld contact fields stay absent."""

from typing import Any

from pydantic import BaseModel, Field, field_validator, model_serializer


def clean_text(value: Any) -> Any:
    """Recursively make strings valid UTF-8 (mail bodies can carry lone surrogates or NULs)."""
    if isinstance(value, str):
        if value.isascii() and "\x00" not in value:
            return value
        fixed = value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
        return fixed.replace("\x00", "")
    if isinstance(value, dict):
        return {k: clean_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_text(v) for v in value]
    return value


class ClasslistMember(BaseModel):
    identifier: str = Field(min_length=1)
    display_name: str | None = None
    email: str | None = None
    role: str | None = None
    role_id: int | None = None
    first_name: str | None = None
    last_name: str | None = None
    profile_identifier: str | None = None
    username: str | None = None
    org_defined_id: str | None = None
    pronouns: str | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _clean(cls, value: Any) -> Any:
        return clean_text(value.strip()) or None if isinstance(value, str) else value

    @model_serializer(mode="wrap")
    def _omit_withheld(self, handler):
        return {key: value for key, value in handler(self).items() if value is not None}
