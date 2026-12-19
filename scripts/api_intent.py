"""Identify specific SOLIDWORKS API lookup candidates in natural language."""
from __future__ import annotations

import re

API_REFERENCE_PATTERN = re.compile(r"(?<![A-Za-z0-9_])(I[A-Za-z][A-Za-z0-9_]{1,126}|sw[A-Za-z0-9_]{1,124}_e)\s*(?:::|\.)\s*([A-Za-z][A-Za-z0-9_]{0,127})(?![A-Za-z0-9_])")
SW_YEAR_PATTERN = re.compile(r"(?<![A-Za-z0-9])(?:solidworks|sw)\s*(20\d{2})(?![0-9])", re.IGNORECASE)
VERSION_YEAR_PATTERN = re.compile(r"\bversion\s+(20\d{2})\b", re.I)

_INTENTS = (
    (r"\b(?:circle|circular sketch)\b", "ISketchManager", "CreateCircleByRadius"),
    (r"\brectangle\b", "ISketchManager", "CreateCenterRectangle"),
    (r"\bextrus(?:e|ion)|\bextrud(?:e|ed|ing)\b", "IFeatureManager", "FeatureExtrusion3"),
    (r"\b(?:cut|drill)\b", "IFeatureManager", "FeatureCut4"),
    (r"\bfillet\b", "IFeatureManager", "FeatureFillet"),
    (r"\b(?:assembly mate|add mate)\b", "IAssemblyDoc", "AddMate5"),
    (r"\bmass properties\b", "IModelDocExtension", "CreateMassProperty"),
    (r"\bdrawing view\b", "IDrawingDoc", "CreateDrawViewFromModelView3"),
    (r"\bopen (?:the )?(?:model|document|part|assembly)\b", "ISldWorks", "OpenDoc6"),
    (r"\bsave (?:the )?(?:model|document|part)\b", "IModelDoc2", "Save3"),
)
_NEGATION = re.compile(r"(?:do not|don't|without|avoid|never)\s*(?:(?:draw|create|sketch)\s+(?:a\s+)?)?$", re.I)


def natural_language_candidates(query: str) -> list[tuple[str, str]]:
    """Return candidates in order of occurrence and skip clearly negated requests."""
    found: list[tuple[int, str, str]] = []
    for pattern, interface, member in _INTENTS:
        for match in re.finditer(pattern, query[:10000], re.IGNORECASE):
            prefix = query[max(0, match.start() - 32):match.start()]
            if _NEGATION.search(prefix):
                continue
            found.append((match.start(), interface, member))
            break
    found.sort(key=lambda item: item[0])
    return [(interface, member) for _, interface, member in found]


def task_candidates(query: str, limit: int = 2) -> tuple[list[tuple[str, str]], set[tuple[str, str]]]:
    """Merge explicit references before inferred candidates, ignoring duplicates by case."""
    references: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for interface, member in API_REFERENCE_PATTERN.findall(query[:10000]):
        key = (interface.casefold(), member.casefold())
        if key not in seen:
            references.append((interface, member))
            seen.add(key)
    explicit_keys = set(seen)
    for interface, member in natural_language_candidates(query):
        key = (interface.casefold(), member.casefold())
        if key not in seen:
            references.append((interface, member))
            seen.add(key)
    return references[:limit], explicit_keys


def task_years(query: str) -> set[int]:
    values = (*SW_YEAR_PATTERN.findall(query[:10000]), *VERSION_YEAR_PATTERN.findall(query[:10000]))
    return {int(year) for year in values if 2010 <= int(year) <= 2035}
