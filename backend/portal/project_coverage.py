"""Переносимый обзор доказательств: без исходников и измерений выполнения."""

from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import ai_guard


class CoverageModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class CoverageSource(CoverageModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    kind: Literal["code", "documentation"]
    repository: str = Field(min_length=1, max_length=120, pattern=r"^[\w.-]+$")
    commit: str = Field(pattern=r"^(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})$")


class CoverageTest(CoverageModel):
    id: str = Field(min_length=1, max_length=160)
    evidence: str = Field(min_length=1, max_length=2000)


class CoverageItem(CoverageModel):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$")
    source: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
    path: str = Field(min_length=1, max_length=500)
    anchor: str = Field(min_length=1, max_length=500)
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    kind: Literal["branch", "condition", "boundary", "requirement"]
    operation: str = Field(default="", max_length=500)
    invariant: str = Field(min_length=1, max_length=2000)
    status: Literal["covered", "gap", "blocked", "unreachable", "not-reviewed"]
    tests: list[CoverageTest] = Field(max_length=200)
    reason: str = Field(max_length=2000)

    @field_validator("path")
    @classmethod
    def relative_git_path(cls, value: str) -> str:
        if (any(char in value for char in "\\:\0") or value.startswith("/")
                or any(part in ("", ".", "..") for part in value.split("/"))
                or any(ord(char) < 32 for char in value)
                or PurePosixPath(value).is_absolute()):
            raise ValueError("нужен относительный Git путь")
        return value

    @model_validator(mode="after")
    def evidence_and_lines(self):
        if self.line_end is not None and (self.line_start is None or self.line_end < self.line_start):
            raise ValueError("неверный диапазон строк")
        if self.status == "covered" and not self.tests:
            raise ValueError("для covered нужно доказательство")
        if self.status in ("blocked", "unreachable") and not self.reason:
            raise ValueError("нужна причина")
        return self


class Coverage(CoverageModel):
    schema_version: Literal["test-coverage-v1"] = Field(alias="schema")
    module: str = Field(min_length=1, max_length=120)
    sources: list[CoverageSource] = Field(min_length=1, max_length=100)
    items: list[CoverageItem] = Field(max_length=10000)

    @model_validator(mode="after")
    def references(self):
        sources = {source.id for source in self.sources}
        if len(sources) != len(self.sources) or len({item.id for item in self.items}) != len(self.items):
            raise ValueError("ID должны быть уникальными")
        if any(item.source not in sources for item in self.items):
            raise ValueError("неизвестный источник")
        return self

    def public_view(self) -> "Coverage":
        # Файлы исходников не открываются. Закрытые пути исключаются целиком,
        # чтобы не публиковать ни якоря, ни доказательства, ни счетчики этих строк.
        data = self.model_dump(by_alias=True)
        data["items"] = [item for item in data["items"] if not ai_guard.in_restricted_dir(item["path"])]

        def strip(value):
            if isinstance(value, str):
                return ai_guard.strip_blocks(value)
            if isinstance(value, list):
                return [strip(item) for item in value]
            if isinstance(value, dict):
                return {key: strip(item) for key, item in value.items()}
            return value

        return Coverage.model_validate(strip(data))
