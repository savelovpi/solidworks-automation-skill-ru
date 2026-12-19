"""Rank registered MCP tools locally. Authorization and execution belong to the gate."""
from __future__ import annotations

import copy
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Any


_CONCEPTS: tuple[tuple[str, ...], ...] = (
    ('interference',),
    ('extrude', 'extrusion', 'sketch'),
    ('cut',),
    ('fillet',),
    ('chamfer',),
    ('revolve',),
    ('shell', 'hollow'),
    ('pattern',),
    ('mirror',),
    ('hole feature', 'hole', 'counterbore', 'countersink'),
    ('hole inspection', 'inspect hole'),
    ('review active', 'review the active'),
    ('mass properties', 'centre of mass', 'center of mass'),
    ('bounding box',),
    ('edges', 'list edges'),
    ('units', 'unit system'),
    ('custom properties',),
    ('configuration',),
    ('update dimension', 'dimension'),
    ('appearance', 'color'),
    ('preview',),
    ('new document', 'new part', 'new assembly', 'new drawing'),
    ('basic part', 'cylinder'),
    ('open document', 'open file'),
    ('save document', 'save as', 'save'),
    ('close document', 'close'),
    ('pack and go', 'pack'),
    ('export',),
    ('batch export',),
    ('bom',),
    ('design spec', 'spec file', 'build from spec', 'spec'),
    ('assembly',),
    ('add component', 'insert component'),
    ('component fixed', 'fixed component', 'set component fixed', 'fix component', 'float component'),
    ('concentric mate', 'concentric'),
    ('coincident mate', 'coincident'),
    ('distance mate', 'distance'),
    ('replace component',),
    ('exclude bodies', 'exclude body'),
    ('drawing',),
    ('create drawing', 'generate drawing'),
    ('review drawing',),
    ('inspect drawing',),
    ('motion study',),
    ('motor', 'rotary motor'),
    ('inspect motion', 'motion audit'),
    ('validate motion',),
    ('loft',),
    ('knit', 'thicken', 'surface'),
    ('routing', 'cable'),
    ('routing preflight',),
    ('connect solidworks', 'connect'),
    ('api lookup', 'api signature', 'lookup api'),
    ('revision', 'version', 'solidworks version'),
    ('open documents', 'active document status', 'document status', 'current document'),
    ('health check',),
    ('recover', 'blocked'),
    ('addin', 'add-in'),
    ('native geometry',),
    ('sweep', 'sweeps', 'round sweep', 'round sweeps'),
    ('import step', 'import part'),
    ('artifact',),
    ('step', 'stp'),
    ('iges', 'igs'),
    ('stl',),
    ('pdf',),
    ('dxf',),
)

_WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+", re.IGNORECASE)


_READ_INTENT = ('list', 'inspect', 'check', 'read', 'review', 'show', 'query', 'get')
_WRITE_INTENT = ('write', 'create', 'add', 'generate', 'export', 'save', 'update', 'set', 'delete', 'close', 'replace', 'import', 'run', 'build', 'pack', 'activate', 'fix')
_READ_VERBS = frozenset({
    "inspect", "list", "check", "validate", "review", "preflight", "status", "read",
    "resolve", "health", "audit", "describe", "search",
})


def _is_read_like(tool_name: str) -> bool:

    return any(part in _READ_VERBS for part in tool_name.split("_")[1:])


_OBJECTS = tuple("file document part assembly drawing model body feature sketch configuration dimension material property view component motor study cable route surface path bom".split())
_GENERIC_ACTION_GROUPS = frozenset({"open document", "save document", "close document", "new document", "preview"})


def _normalize(value: str) -> str:
    return " ".join(value.casefold().replace("_", " ").replace("-", " ").split())


def _contains(text: str, term: str) -> bool:
    term = _normalize(term)
    if not term:
        return False
    if re.search(r"[\u3400-\u9fff]", term):
        return term in text
    return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None


def _metadata(tool: Any) -> dict[str, Any]:
    if isinstance(tool, Mapping):
        value = dict(tool)
    elif hasattr(tool, "model_dump"):
        value = tool.model_dump(by_alias=True, exclude_none=True)
    else:
        raise TypeError("Expected a mapping or an MCP tool")
    name = value.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("Tool name must be a non-empty string")

    if "inputSchema" not in value and "parameters" in value:
        value["inputSchema"] = value.pop("parameters")
    return copy.deepcopy(value)


class ToolCatalog:
    """Snapshot the registry. Rebuild when tool registration changes."""

    def __init__(self, tools: Sequence[Any], *, read_names: Collection[str] | None = None):
        self._tools: dict[str, dict[str, Any]] = {}
        self._name: dict[str, str] = {}
        self._text: dict[str, str] = {}

        self._read_names = None if read_names is None else frozenset(read_names)
        for item in tools:
            tool = _metadata(item)
            name = tool["name"]
            if name in self._tools:
                raise ValueError(f"Duplicate tool name: {name}")
            self._tools[name] = tool
            self._name[name] = _normalize(name)
            self._text[name] = _normalize(
                " ".join(str(tool.get(k) or "") for k in ("name", "title", "description"))
            )

    def describe(self, name: str) -> dict[str, Any] | None:
        """Copy the complete schema and annotations or return None for an unknown name."""
        item = self._tools.get(name)
        return copy.deepcopy(item) if item is not None else None

    def _is_read(self, name: str) -> bool:
        if self._read_names is None:
            return _is_read_like(name)
        return name in self._read_names

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Return ranked candidates. Check names and authorize every call before dispatch."""
        if not isinstance(query, str) or not query.strip() or len(query) > 512:
            raise ValueError("Enter a query of 1 to 512 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
            raise ValueError("Limit must be an integer from 1 to 20")
        q = _normalize(query)
        groups = [group for group in _CONCEPTS if any(_contains(q, term) for term in group)]
        if not any(_contains(q, term) for term in _OBJECTS):
            groups = [group for group in groups if group[0] not in _GENERIC_ACTION_GROUPS]
        words = {w for w in _WORDS.findall(q) if len(w) >= 2}

        if groups:
            words.discard("solidworks")

        read_intent = any(_contains(q, term) for term in _READ_INTENT)
        write_intent = any(_contains(q, term) for term in _WRITE_INTENT)
        intent = 0 if read_intent == write_intent else (1 if read_intent else -1)
        matches: list[tuple[int, str]] = []
        for name, text in self._text.items():
            normalized_name = self._name[name]
            score = 1000 if q == normalized_name else 0

            if len(q) >= 3 and _contains(normalized_name, q):
                score += 30
            elif len(q) >= 3 and _contains(text, q):
                score += 20

            for group in groups:
                if any(_contains(normalized_name, term) for term in group):
                    score += 18
                elif any(_contains(text, term) for term in group):
                    score += 8
            for word in words:
                if _contains(normalized_name, word):
                    score += 6
                elif _contains(text, word):
                    score += 1

            if groups and score and _contains(q, "solidworks") and _contains(normalized_name, "solidworks"):
                score += 1

            if score and intent:
                score += 6 if self._is_read(name) == (intent > 0) else -6
            if score:
                matches.append((score, name))
        matches.sort(key=lambda item: (-item[0], item[1]))
        result = []
        for score, name in matches[:limit]:
            description = str(self._tools[name].get("description") or "").strip().split("\n", 1)[0]
            result.append({"name": name, "description": description[:240], "score": score})
        return result
