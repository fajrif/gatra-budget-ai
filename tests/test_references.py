"""Matching a file's names and No SP2K to the master data (the names are the dev database's)."""

import pytest

from app.clients.backend import BackendClient
from app.excel.references import Entry, References, load_references
from app.excel.templates import Reference
from tests.fake_backend import FakeBackend

REFERENCES = References(
    {
        "project": [
            Entry("SP2K-001", "Pengadaan TAD 1", ("2026-10", "2026-11")),
            Entry("SP2K/DEMO/2026/001", "Pengadaan TAD Sumbar Jan-Feb 2026"),
            Entry("SP2K/DEMO/2026/002", "Pengadaan TAD Sumbar Mar-Apr 2026 [SPR]"),
            Entry("SP2K/DEMO/2026/003", "Pengadaan TAD Sumbar Mei-Okt 2026"),
            Entry("SP2K/DEMO/2026/004", "Jasa EOS Sumut Jan-Jun 2026"),
        ],
        "cost_type": [
            Entry(name)
            for name in (
                "Akomodasi",
                "BPJS Kesehatan",
                "BPJS Ketenagakerjaan",
                "Gaji & Tunjangan",
                "Rekrutmen",
                "Transportasi Lapangan",
            )
        ],
        "deduction_type": [Entry("Denda"), Entry("Denda Administratif"), Entry("PPh Badan")],
        "contract_type": [Entry("EOS"), Entry("TAD")],
    }
)


@pytest.mark.parametrize(
    ("reference", "value", "status", "name"),
    [
        ("project", "sp2k-001", "exact", "SP2K-001"),
        ("cost_type", "gaji & tunjangan", "exact", "Gaji & Tunjangan"),
        ("project", "SP2K DEMO 2026 001", "auto", "SP2K/DEMO/2026/001"),
        ("project", "sp2k.demo.2026.002", "auto", "SP2K/DEMO/2026/002"),
        ("cost_type", "Gaji dan Tunjangan", "auto", "Gaji & Tunjangan"),
        ("cost_type", "BPJS-Kesehatan", "auto", "BPJS Kesehatan"),
    ],
)
def test_a_value_the_system_has(reference: Reference, value: str, status: str, name: str) -> None:
    match = REFERENCES.match(reference, value)
    assert (match.status, match.name) == (status, name)


@pytest.mark.parametrize("value", ["SP2K-002", "SP2K-ICON-2026-001"])
def test_a_code_that_is_only_similar_is_not_suggested(value: str) -> None:
    assert REFERENCES.match("project", value).status == "missing"


@pytest.mark.parametrize(
    ("value", "first"),
    [
        ("SP2K/DEMO/2026/01", "SP2K/DEMO/2026/001"),
        ("SP2K-01", "SP2K-001"),
        ("DEMO/2026/004", "SP2K/DEMO/2026/004"),
    ],
)
def test_a_very_close_code_is_only_suggested(value: str, first: str) -> None:
    match = REFERENCES.match("project", value)
    assert match.status == "ask"
    assert match.name is None
    assert match.candidates[0].name == first


def test_separators_are_not_dropped() -> None:
    references = References({"project": [Entry("SP2K/2026/01-1")]})
    assert references.match("project", "SP2K/2026/011").name is None


def test_a_project_named_by_its_title_is_only_suggested() -> None:
    match = REFERENCES.match("project", "Pengadaan TAD Sumbar Jan - Feb 2026")
    assert match.status == "ask"
    assert match.candidates[0].name == "SP2K/DEMO/2026/001"
    assert match.candidates[0].label == "Pengadaan TAD Sumbar Jan-Feb 2026"


@pytest.mark.parametrize(
    ("reference", "value", "candidates"),
    [
        ("cost_type", "BPJS", {"BPJS Kesehatan", "BPJS Ketenagakerjaan"}),
        ("cost_type", "Transport", {"Transportasi Lapangan"}),
        ("deduction_type", "Denda Admin", {"Denda", "Denda Administratif"}),
    ],
)
def test_a_similar_name_is_asked(reference: Reference, value: str, candidates: set[str]) -> None:
    match = REFERENCES.match(reference, value)
    assert match.status == "ask"
    assert {c.name for c in match.candidates} == candidates


def test_equal_to_two_entries_once_separators_are_ignored_is_asked() -> None:
    references = References({"cost_type": [Entry("ATK - Kantor"), Entry("ATK/Kantor")]})
    match = references.match("cost_type", "ATK Kantor")
    assert match.status == "ask"
    assert [c.name for c in match.candidates] == ["ATK - Kantor", "ATK/Kantor"]


def test_nothing_close() -> None:
    assert REFERENCES.match("contract_type", "Project").status == "missing"


async def test_only_the_master_data_needed_is_loaded_with_the_users_token(
    fake_backend: FakeBackend,
) -> None:
    project = {
        "id": "p1",
        "no_sp2k": "SP2K-001",
        "judul_pekerjaan": "Pengadaan TAD 1",
        "tanggal_mulai": "2026-10-01",
        "tanggal_selesai": "2026-11-30",
    }
    fake_backend.reply("/api/projects", {"projects": [project], "pagination": {}})
    fake_backend.reply("/api/deduction-types", {"deduction_types": [{"id": "d1", "nama": "Denda"}]})
    async with fake_backend.client() as http:
        references = await load_references(
            BackendClient(http), "token-budi", ["project", "deduction_type", "project"]
        )

    requests = fake_backend.requests
    assert sorted(r.url.path for r in requests) == ["/api/deduction-types", "/api/projects"]
    assert {r.url.params["all"] for r in requests} == {"true"}
    assert {r.headers["Authorization"] for r in requests} == {"Bearer token-budi"}
    assert references.entry("project", "sp2k-001") == Entry(
        "SP2K-001", "Pengadaan TAD 1", ("2026-10", "2026-11")
    )
    assert references.entry("deduction_type", "denda") == Entry("Denda")


async def test_an_empty_list_may_arrive_as_null(fake_backend: FakeBackend) -> None:
    # The backend sent null for project groups while none existed.
    fake_backend.reply("/api/project-groups", {"project_groups": None, "pagination": {}})
    async with fake_backend.client() as http:
        references = await load_references(BackendClient(http), "token-budi", ["project_group"])

    assert references.entries("project_group") == ()
    assert references.match("project_group", "TAD Sumbar").status == "missing"
