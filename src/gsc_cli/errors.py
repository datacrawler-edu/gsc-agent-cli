"""Excepciones del dominio para gsc-cli."""

from __future__ import annotations


class ToolError(Exception):
    """Error de validación, autenticación o API destinado al usuario o agente."""
