"""Normalización y exportación de filas de Search Analytics a CSV y Excel (XLSX)."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List


def normalize_rows(rows: List[Dict[str, Any]], dimensions: List[str]) -> List[Dict[str, Any]]:
    """Convierte las filas crudas de la API en diccionarios planos con dimensiones y métricas."""
    result: List[Dict[str, Any]] = []
    for row in rows:
        keys = row.get("keys", [])
        item: Dict[str, Any] = {
            dim: keys[i] if i < len(keys) else "" for i, dim in enumerate(dimensions)
        }
        item["clicks"] = row.get("clicks", 0.0)
        item["impressions"] = row.get("impressions", 0.0)
        item["ctr"] = row.get("ctr", 0.0)
        item["position"] = row.get("position", 0.0)
        result.append(item)
    return result


def write_csv(output_file: Path, rows: List[Dict[str, Any]], dimensions: List[str]) -> None:
    """Guarda las filas normalizadas en formato CSV UTF-8."""
    fields = dimensions + ["clicks", "impressions", "ctr", "position"]
    with output_file.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def write_excel(output_file: Path, rows: List[Dict[str, Any]], dimensions: List[str]) -> None:
    """Guarda las filas normalizadas en formato Excel (.xlsx). Importa openpyxl bajo demanda."""
    from openpyxl import Workbook  # Lazy import: ahorra tiempo de arranque en comandos sin XLSX

    fields = dimensions + ["clicks", "impressions", "ctr", "position"]
    wb = Workbook()
    ws = wb.active
    ws.title = "search_console"
    ws.append(fields)
    for row in rows:
        ws.append([row.get(field, "") for field in fields])
    wb.save(output_file)
