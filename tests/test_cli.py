"""Tests de la interfaz CLI (argumentos, perfiles, skill, salida JSON y lazy imports)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from gsc_cli import cli, core


def test_profile_flag_accepted_before_and_after_subcommand():
    parser = cli.build_parser()

    a1 = parser.parse_args(["--profile", "cliente1", "consultar", "--site", "ejemplo.com"])
    assert a1.profile == "cliente1"

    a2 = parser.parse_args(["consultar", "--profile", "cliente2", "--site", "ejemplo.com"])
    assert a2.profile == "cliente2"

    a3 = parser.parse_args(["--profile", "cliente3", "auth", "status"])
    assert a3.profile == "cliente3"

    a4 = parser.parse_args(["auth", "status", "--profile", "cliente4"])
    assert a4.profile == "cliente4"


def test_lazy_imports_keep_cli_startup_lightweight():
    """Importar cli y ejecutar `auth status` no debe cargar googleapiclient ni openpyxl."""
    code = (
        "import os, sys, tempfile; "
        "os.environ['GSC_CONFIG_DIR'] = tempfile.mkdtemp(); "
        "from gsc_cli import cli; "
        "assert cli.main(['auth', 'status']) == 0; "
        "assert 'googleapiclient' not in sys.modules; "
        "assert 'openpyxl' not in sys.modules; "
        "print('LAZY_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "LAZY_OK" in proc.stdout


def test_auth_status_cli_outputs_valid_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("GSC_CONFIG_DIR", str(tmp_path / "cfg"))
    for var in ("GSC_PROFILE", "GSC_SERVICE_ACCOUNT", "GSC_CLIENT_SECRETS", "GSC_TOKEN_FILE"):
        monkeypatch.delenv(var, raising=False)

    code = cli.main(["auth", "status", "--pretty"])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["profile"] == "default"
    assert out["authenticated"] is False
    assert out["auth_method"] == "none"


def test_skill_command_stdout_and_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    code = cli.main(["skill", "--format", "agents"])
    assert code == 0
    out_en = capsys.readouterr().out
    assert "Google Search Console" in out_en
    assert "gsc query" in out_en

    code = cli.main(["skill", "--format", "agents", "--lang", "es"])
    assert code == 0
    out_es = capsys.readouterr().out
    assert "gsc consultar" in out_es

    skill_file = tmp_path / "gsc-cli" / "SKILL.md"
    code = cli.main(["skill", "--format", "skill", "--lang", "en", "--out", str(skill_file)])
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert Path(summary["written"]) == skill_file.resolve()
    assert summary["lang"] == "en"
    content = skill_file.read_text(encoding="utf-8")
    assert content.startswith("---\nname: gsc-cli\n")


def test_english_command_aliases_map_to_same_handlers():
    parser = cli.build_parser()
    assert parser.parse_args(["sites"]).func is cli._cmd_listar_propiedades
    assert parser.parse_args(["site", "--site", "sc-domain:example.com"]).func is cli._cmd_obtener_propiedad
    assert parser.parse_args(["query", "--site", "sc-domain:example.com"]).func is cli._cmd_consultar
    assert parser.parse_args(["compare", "--site", "sc-domain:example.com", "--days", "28"]).func is cli._cmd_comparar
    assert parser.parse_args(["inspect", "--site", "sc-domain:example.com", "--url", "https://example.com/"]).func is cli._cmd_inspeccionar
    assert parser.parse_args(["sitemaps", "--site", "sc-domain:example.com"]).func is cli._cmd_listar_sitemaps
    assert parser.parse_args(["sitemap", "--site", "sc-domain:example.com", "--feedpath", "https://example.com/sitemap.xml"]).func is cli._cmd_obtener_sitemap
    assert parser.parse_args(["export", "--site", "sc-domain:example.com"]).func is cli._cmd_exportar


def test_unauthenticated_query_returns_exit_code_1_on_stderr(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("GSC_CONFIG_DIR", str(tmp_path / "cfg"))
    for var in ("GSC_PROFILE", "GSC_SERVICE_ACCOUNT", "GSC_CLIENT_SECRETS", "GSC_TOKEN_FILE"):
        monkeypatch.delenv(var, raising=False)

    code = cli.main(["listar-propiedades"])
    assert code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "ERROR:" in captured.err
    assert "gsc auth login" in captured.err


def test_json_out_filters_days_fields_and_urls_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    filters_file = tmp_path / "filtros.json"
    filters_file.write_text(
        json.dumps([{"dimension": "query", "operator": "contains", "expression": "seo"}]),
        encoding="utf-8",
    )
    out_file = tmp_path / "salida.json"

    with patch.object(core, "consultar_rendimiento", return_value={"ok": True, "rows": []}) as mock_fn:
        code = cli.main(
            [
                "consultar",
                "--site",
                "sc-domain:ejemplo.com",
                "--days",
                "90",
                "--dims",
                "",
                "--fields",
                "clicks,impressions",
                "--filters",
                f"@{filters_file}",
                "--json-out",
                str(out_file),
            ]
        )

    assert code == 0
    assert mock_fn.call_args.kwargs["dimensions"] == []
    assert mock_fn.call_args.kwargs["days"] == 90
    assert mock_fn.call_args.kwargs["fields"] == ["clicks", "impressions"]
    assert mock_fn.call_args.kwargs["filters"][0]["expression"] == "seo"
    summary = json.loads(capsys.readouterr().out)
    assert Path(summary["written"]) == out_file.resolve()
    assert json.loads(out_file.read_text(encoding="utf-8")) == {"ok": True, "rows": []}

    urls_file = tmp_path / "urls.txt"
    urls_file.write_text("https://ejemplo.com/\nhttps://ejemplo.com/a/\n", encoding="utf-8")
    with patch.object(core, "inspeccionar_lote", return_value={"total": 2, "results": []}) as mock_batch:
        code = cli.main(
            [
                "inspeccionar",
                "--site",
                "sc-domain:ejemplo.com",
                "--urls-file",
                str(urls_file),
                "--delay",
                "0.25",
            ]
        )
    assert code == 0
    assert mock_batch.call_args.kwargs["summary"] is True
    assert mock_batch.call_args.kwargs["delay"] == 0.25
    assert len(mock_batch.call_args.kwargs["urls"]) == 2
