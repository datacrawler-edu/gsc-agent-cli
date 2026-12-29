"""Tests de validaciones, caché, reintentos, paralelismo y lógica en core.py."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from gsc_cli import core
from gsc_cli.errors import ToolError


@pytest.fixture(autouse=True)
def reset_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GSC_CONFIG_DIR", str(tmp_path / "cfg"))
    for var in (
        "GSC_DEFAULT_SITE",
        "GSC_EXPORT_DIR",
        "GSC_PROFILE",
        "GSC_SERVICE_ACCOUNT",
        "GSC_TOKEN_FILE",
        "GSC_MAX_RETRIES",
    ):
        monkeypatch.delenv(var, raising=False)
    core.clear_sites_cache()


def test_date_validation_and_compare_shortcuts():
    assert core._validate_date_range("2026-10-01", "2026-10-28") == ("2026-10-01", "2026-10-28")
    with pytest.raises(ToolError):
        core._validate_date_range("2026-10-28", "2026-10-01")
    with pytest.raises(ToolError):
        core._validate_date_range("28-10-2026", "2026-10-28")

    # --days 7 calcula periodo B = últimos 7 días completos y A = los 7 anteriores.
    a_start, a_end, b_start, b_end = core._resolve_compare_ranges("", "", "", "", days=7, yoy=False)
    yesterday = date.today() - timedelta(days=1)
    assert b_end == yesterday.isoformat()
    assert b_start == (yesterday - timedelta(days=6)).isoformat()
    assert a_end == (yesterday - timedelta(days=7)).isoformat()
    assert a_start == (yesterday - timedelta(days=13)).isoformat()

    # --days 7 --yoy compara frente al año anterior.
    ya_start, ya_end, yb_start, yb_end = core._resolve_compare_ranges("", "", "", "", days=7, yoy=True)
    assert yb_start == b_start and yb_end == b_end
    assert ya_end.startswith(str(yesterday.year - 1))


def test_dimensions_and_filters_validation():
    assert core._validate_dimensions(["Query", "search-appearance"], ["query"]) == [
        "query",
        "searchAppearance",
    ]
    assert core._validate_dimensions([], ["query"]) == []
    with pytest.raises(ToolError):
        core._validate_dimensions(["invalida"], ["query"])

    groups = core._build_filter_groups(
        filters=[{"dimension": "query", "operator": "contains", "expression": "seo"}],
        filter_groups=[
            {
                "groupType": "or",
                "filters": [{"dimension": "device", "operator": "equals", "expression": "MOBILE"}],
                "filterLists": [{"dimension": "country", "expressions": ["esp", "mex"]}],
            }
        ],
    )
    assert len(groups) == 2
    assert groups[0]["groupType"] == "or"
    assert groups[0]["filterLists"][0]["expressions"] == ["esp", "mex"]
    assert groups[1]["groupType"] == "AND"

    with pytest.raises(ToolError):
        core._build_filter_groups(
            filters=None,
            filter_groups=[{"filterLists": [{"dimension": "query", "expressions": ["a"]}]}],
        )


def test_canonical_site_skips_sites_list_and_disk_cache_reuses_aliases():
    fake_service = MagicMock()
    fake_service.sites().list().execute.return_value = {
        "siteEntry": [{"siteUrl": "sc-domain:ejemplo.com", "permissionLevel": "siteOwner"}]
    }

    with patch.object(core, "get_service", return_value=fake_service):
        # URL canónica: 0 llamadas a sites.list
        assert core._resolve_site_url("sc-domain:ejemplo.com") == "sc-domain:ejemplo.com"
        assert core._resolve_site_url("https://www.ejemplo.com/") == "https://www.ejemplo.com/"
        assert fake_service.sites().list().execute.call_count == 0

        # Alias corto: llama 1 vez a sites.list y guarda caché en disco
        assert core._resolve_site_url("ejemplo.com") == "sc-domain:ejemplo.com"
        assert fake_service.sites().list().execute.call_count == 1

        # Simulamos nuevo proceso limpiando caché en memoria: debe leer de disco sin llamar a la API
        core.clear_sites_cache()
        assert core._resolve_site_url("ejemplo.com") == "sc-domain:ejemplo.com"
        assert fake_service.sites().list().execute.call_count == 1


def test_execute_retries_on_429_and_succeeds():
    from googleapiclient.errors import HttpError

    resp = MagicMock()
    resp.status = 429
    resp.reason = "Too Many Requests"
    resp.get.return_value = None
    err_429 = HttpError(resp, b'{"error": {"message": "Rate limit"}}')

    req = MagicMock()
    req.execute.side_effect = [err_429, {"rows": []}]

    with patch.object(core.time, "sleep") as mock_sleep:
        out = core._execute(req, "test")

    assert out == {"rows": []}
    assert req.execute.call_count == 2
    mock_sleep.assert_called_once()


def test_consultar_comparar_fields_y_exportar_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_service = MagicMock()
    fake_service.sites().list().execute.return_value = {
        "siteEntry": [
            {"siteUrl": "sc-domain:ejemplo.com", "permissionLevel": "siteOwner"},
        ]
    }

    def query_side_effect(siteUrl, body):
        req = MagicMock()
        start = body["startDate"]
        if start == "2026-10-01" and body["dimensions"] == ["query"]:
            req.execute.return_value = {
                "rows": [
                    {"keys": ["seo tecnico"], "clicks": 10.0, "impressions": 100.0, "ctr": 0.1, "position": 3.5},
                    {"keys": ["gsc cli"], "clicks": 25.0, "impressions": 200.0, "ctr": 0.125, "position": 2.0},
                ]
            }
        elif start == "2026-09-01":
            req.execute.return_value = {
                "rows": [
                    {"keys": ["seo tecnico"], "clicks": 10.0, "impressions": 100.0, "ctr": 0.1, "position": 5.0},
                ]
            }
        elif start == "2026-10-02":
            req.execute.return_value = {
                "rows": [
                    {"keys": ["seo tecnico"], "clicks": 20.0, "impressions": 150.0, "ctr": 0.1333, "position": 3.0},
                ]
            }
        else:
            req.execute.return_value = {
                "rows": [
                    {
                        "keys": ["gsc cli", "https://ejemplo.com/"],
                        "clicks": 12.0,
                        "impressions": 80.0,
                        "ctr": 0.15,
                        "position": 4.2,
                    }
                ]
            }
        return req

    fake_service.searchanalytics().query.side_effect = query_side_effect
    monkeypatch.chdir(tmp_path)

    with patch.object(core, "get_service", return_value=fake_service):
        res = core.consultar_rendimiento(
            site_url="ejemplo.com",
            start_date="2026-10-01",
            end_date="2026-10-28",
            dimensions=["query"],
            sort_by="clicks",
            limit=10,
            fields=["query", "clicks"],
        )
        assert res["site_url"] == "sc-domain:ejemplo.com"
        assert res["returned_rows"] == 2
        assert res["rows"][0] == {"query": "gsc cli", "clicks": 25.0}
        assert res["totals"]["clicks"] == 35.0

        cmp_res = core.comparar_periodos(
            site_url="sc-domain:ejemplo.com",
            period_a_start="2026-09-01",
            period_a_end="2026-09-28",
            period_b_start="2026-10-02",
            period_b_end="2026-10-29",
            fields=["query", "clicks_delta", "position_delta"],
        )
        row = cmp_res["rows"][0]
        assert row == {"query": "seo tecnico", "clicks_delta": 10.0, "position_delta": -2.0}

        exp_res = core.exportar_datos(
            site_url="sc-domain:ejemplo.com",
            start_date="2026-10-01",
            end_date="2026-10-28",
            output_path="reporte.csv",
            format="both",
        )
        assert exp_res["rows_exported"] == 1
        assert Path(exp_res["files"]["csv"]).is_file()
        assert Path(exp_res["files"]["xlsx"]).is_file()


def test_inspeccionar_summary_y_lote():
    fake_service = MagicMock()
    sample_inspection = {
        "inspectionResult": {
            "inspectionResultLink": "https://search.google.com/search-console/inspect?...",
            "indexStatusResult": {
                "verdict": "PASS",
                "coverageState": "Enviada e indexada",
                "indexingState": "INDEXING_ALLOWED",
                "pageFetchState": "SUCCESSFUL",
                "robotsTxtState": "ALLOWED",
                "crawledAs": "MOBILE",
                "lastCrawlTime": "2026-12-20T10:00:00Z",
                "googleCanonical": "https://ejemplo.com/",
                "userCanonical": "https://ejemplo.com/",
                "sitemap": ["https://ejemplo.com/sitemap.xml"],
                "referringUrls": [],
            },
            "richResultsResult": {
                "verdict": "PASS",
                "detectedItems": [{"richResultType": "Breadcrumbs"}],
            },
        }
    }
    fake_service.urlInspection().index().inspect().execute.return_value = sample_inspection

    with patch.object(core, "get_service", return_value=fake_service):
        single = core.inspeccionar_url(
            site_url="sc-domain:ejemplo.com",
            inspection_url="https://ejemplo.com/",
            summary=True,
        )
        assert single["summary"]["verdict"] == "PASS"
        assert single["summary"]["rich_results_types"] == ["Breadcrumbs"]
        assert "inspection_result" not in single

        batch = core.inspeccionar_lote(
            site_url="sc-domain:ejemplo.com",
            urls=["https://ejemplo.com/", "# comentario", "https://ejemplo.com/", "https://ejemplo.com/blog/"],
            summary=True,
        )
        assert batch["total"] == 2
        assert batch["succeeded"] == 2
        assert batch["failed"] == 0
        assert batch["results"][0]["summary"]["verdict"] == "PASS"
