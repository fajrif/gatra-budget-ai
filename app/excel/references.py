"""The master data an import row names, and how a value from a file is matched to it.

The backend finds a project by No SP2K and master data by name, trimmed and ignoring case
(helpers.NormalizeKey). A file often spells them a little differently, so each value gets one of:

- exact: the backend would find it as it is (only the system's spelling is put in);
- auto: equal once case, spaces and separators are ignored ("SP2K DEMO 2026 001" is
  "SP2K/DEMO/2026/001", "Gaji dan Tunjangan" is "Gaji & Tunjangan"): replaced, and reported;
  So is a project named by exactly its title, when only one project has it, or only one
  whose contract covers the row's billing months;
- ask: only similar, or equal to more than one entry; the user picks one of the candidates;
- missing: nothing close enough.

A similar value is never replaced on its own: "SP2K-002" scores 88 against "SP2K-001", and a
name can be close to a different cost type. Those wait for the user.
"""

import asyncio
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from rapidfuzz import fuzz, process, utils

from app.clients.backend import BackendClient
from app.excel.templates import Reference

type Status = Literal["exact", "auto", "ask", "missing"]
type Scorer = Callable[..., float]

CODE_CUTOFF = 90  # a code differs from another by one character: suggest only very close ones
NAME_CUTOFF = 80
SUGGESTIONS = 5


@dataclass(frozen=True)
class Source:
    """Where the backend lists one kind of master data (every user may read it)."""

    path: str
    key: str  # the list in the response
    name: str  # the field the import refers to it by
    label: str | None = None  # a second field worth showing, and matching, next to the name


SOURCES: dict[Reference, Source] = {
    "project": Source("/api/projects", "projects", "no_sp2k", label="judul_pekerjaan"),
    "client": Source("/api/clients", "clients", "name"),
    "contract_type": Source("/api/contract-types", "contract_types", "name"),
    "project_group": Source("/api/project-groups", "project_groups", "nama"),
    "cost_type": Source("/api/cost-types", "cost_types", "nama_biaya"),
    "operational_cost_type": Source(
        "/api/operational-cost-types", "operational_cost_types", "nama_biaya"
    ),
    "deduction_type": Source("/api/deduction-types", "deduction_types", "nama"),
}

CODES: frozenset[Reference] = frozenset({"project"})


@dataclass(frozen=True)
class Entry:
    name: str  # as the system spells it
    label: str | None = None  # a project's title
    months: tuple[str, str] | None = None  # a project's contract: first and last YYYY-MM


@dataclass(frozen=True)
class Candidate:
    name: str
    label: str | None
    score: int


@dataclass(frozen=True)
class Match:
    status: Status
    name: str | None = None  # the value to send, for exact and auto
    candidates: tuple[Candidate, ...] = ()  # for ask


def key(value: str) -> str:
    """How the backend compares names and codes: helpers.NormalizeKey."""
    return value.strip().lower()


_AND = re.compile(r"\s*&\s*")
_SEPARATORS = re.compile(r"[\s\-/\\.,_:;]+")


def loose(value: str) -> str:
    """The value with case, spacing and the kind of separator ignored. Separators are kept as
    one "-" rather than dropped, so "A/1-1" and "A/11" stay two different codes."""
    text = _AND.sub(" dan ", value.lower())
    return _SEPARATORS.sub("-", text).strip("-")


def title_key(value: str) -> str:
    return " ".join(value.split()).casefold()


def _covers(entry: Entry, months: tuple[str, ...]) -> bool:
    return entry.months is not None and all(
        entry.months[0] <= month <= entry.months[1] for month in months
    )


class References:
    def __init__(self, entries: Mapping[Reference, Iterable[Entry]]) -> None:
        self._entries: dict[Reference, tuple[Entry, ...]] = {
            reference: tuple(items) for reference, items in entries.items()
        }
        self._exact: dict[Reference, dict[str, Entry]] = {
            reference: {key(entry.name): entry for entry in items}
            for reference, items in self._entries.items()
        }
        self._titles: dict[Reference, dict[str, list[Entry]]] = {}
        for reference, items in self._entries.items():
            titles = self._titles.setdefault(reference, {})
            for entry in items:
                if entry.label:
                    titles.setdefault(title_key(entry.label), []).append(entry)
        self._loose: dict[Reference, dict[str, list[Entry]]] = {}
        for reference, items in self._entries.items():
            index = self._loose.setdefault(reference, {})
            for entry in items:
                index.setdefault(loose(entry.name), []).append(entry)

    def entries(self, reference: Reference) -> tuple[Entry, ...]:
        """Every entry of one list, in the order the backend gave them."""
        return self._entries[reference]

    def entry(self, reference: Reference, name: str) -> Entry | None:
        """The entry the backend would find for this name."""
        return self._exact[reference].get(key(name))

    def titled(self, title: str) -> tuple[Entry, ...]:
        """The projects of exactly this title."""
        return tuple(self._titles["project"].get(title_key(title), []))

    def match(self, reference: Reference, value: str, months: tuple[str, ...] = ()) -> Match:
        """months: the billing months of the row, to choose between projects of one title."""
        if (entry := self.entry(reference, value)) is not None:
            return Match("exact", entry.name)
        same = self._loose[reference].get(loose(value), [])
        if len(same) == 1:
            return Match("auto", same[0].name)
        if same:
            return Match("ask", candidates=tuple(Candidate(e.name, e.label, 100) for e in same))
        titled = self._titles[reference].get(title_key(value), [])
        if len(titled) > 1 and months:
            covering = [e for e in titled if _covers(e, months)]
            titled = covering or titled
        if len(titled) == 1:
            return Match("auto", titled[0].name)
        if titled:
            listed = tuple(Candidate(e.name, e.label, 100) for e in titled[:SUGGESTIONS])
            return Match("ask", candidates=listed)
        candidates = self._similar(reference, value)
        return Match("ask", candidates=candidates) if candidates else Match("missing")

    def _similar(self, reference: Reference, value: str) -> tuple[Candidate, ...]:
        items = self._entries[reference]
        cutoff = CODE_CUTOFF if reference in CODES else NAME_CUTOFF
        scores: dict[int, float] = {}
        for _, score, index in _extract(value, [e.name for e in items], fuzz.WRatio, cutoff):
            scores[index] = score
        # A project may be named by its title instead of its code. The whole title must be
        # alike (ratio, not WRatio's best part, which matches any code to a title holding its
        # year), and since periods of one contract often share a title, this only suggests.
        labels = {i: e.label for i, e in enumerate(items) if e.label}
        for _, score, index in _extract(value, labels, fuzz.ratio, NAME_CUTOFF):
            scores[index] = max(score, scores.get(index, 0))
        best = sorted(scores.items(), key=lambda item: -item[1])[:SUGGESTIONS]
        return tuple(Candidate(items[i].name, items[i].label, round(score)) for i, score in best)


def _extract(
    value: str, choices: list[str] | dict[int, str], scorer: Scorer, cutoff: int
) -> list[tuple[str, float, int]]:
    return process.extract(
        value,
        choices,
        scorer=scorer,
        processor=utils.default_process,
        limit=SUGGESTIONS,
        score_cutoff=cutoff,
    )


async def load_references(
    backend: BackendClient, token: str, references: Iterable[Reference]
) -> References:
    """Fetch the master data the references need, with the user's own token."""
    wanted = sorted(set(references))
    lists = await asyncio.gather(*(_load(backend, token, reference) for reference in wanted))
    return References(dict(zip(wanted, lists, strict=True)))


async def _load(backend: BackendClient, token: str, reference: Reference) -> list[Entry]:
    source = SOURCES[reference]
    data = await backend.get(source.path, token, params={"all": "true"})
    return [
        Entry(
            name=item[source.name],
            label=item.get(source.label) if source.label else None,
            months=_contract(item) if reference == "project" else None,
        )
        for item in data[source.key] or []  # an empty list may arrive as null
    ]


def _contract(project: Mapping[str, str]) -> tuple[str, str]:
    """The first and last month of a project's contract (dates arrive as YYYY-MM-DD)."""
    return project["tanggal_mulai"][:7], project["tanggal_selesai"][:7]
