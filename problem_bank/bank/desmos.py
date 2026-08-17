"""Build safe, presentation-only configuration for the Desmos calculator.

The API key is intentionally read from the environment-backed Django setting.
It is sent only to authenticated question pages where calculator use is allowed.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

from django.conf import settings

from .models import ItemRevision


DESMOS_API_BASE = "https://www.desmos.com/api/v1.12/calculator.js"


def _number_token(value: object) -> str | None:
    """Return a Desmos-safe decimal token, or ``None`` for non-numeric data."""

    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or abs(number.adjusted()) > 100:
        return None

    token = format(number, "f")
    if "." in token:
        token = token.rstrip("0").rstrip(".")
    return "0" if token in {"", "-0"} else token


def _dataset_rows(revision: ItemRevision) -> list[dict[str, str]]:
    stimulus = revision.stimulus
    if not stimulus or not isinstance(stimulus.data, dict):
        return []

    raw_series = stimulus.data.get("series", [])
    if not isinstance(raw_series, list):
        return []

    candidates: list[tuple[str, list[str]]] = []
    for position, series in enumerate(raw_series, start=1):
        if not isinstance(series, dict):
            continue
        values = series.get("values")
        if not isinstance(values, list) or not values:
            continue
        tokens = [_number_token(value) for value in values]
        # Omit the entire series instead of silently changing an authored dataset.
        if any(token is None for token in tokens):
            continue
        candidates.append(
            (
                str(series.get("name") or f"Data series {position}"),
                [token for token in tokens if token is not None],
            )
        )

    rows: list[dict[str, str]] = []
    multiple = len(candidates) > 1
    for position, (name, tokens) in enumerate(candidates, start=1):
        variable = f"L_{position}" if multiple else "L"
        expression = f"{variable}=[{','.join(tokens)}]"
        rows.append(
            {
                "name": name,
                "variable": variable,
                "expression": expression,
            }
        )
    return rows


def build_desmos_context(revision: ItemRevision) -> dict[str, object]:
    """Return calculator guidance and, when configured, an embed payload."""

    if not revision.calculator_allowed:
        return {}

    rows = _dataset_rows(revision)
    example_variable = rows[0]["variable"] if rows else "L"
    commands = (
        (f"mean({example_variable})", "Mean"),
        (f"median({example_variable})", "Median"),
        (f"quartile({example_variable},1)", "First quartile"),
        (f"quartile({example_variable},3)", "Third quartile"),
        (f"stdev({example_variable})", "Sample standard deviation"),
        (f"stdevp({example_variable})", "Population standard deviation"),
        (f"dotplot({example_variable})", "Dotplot"),
        (f"boxplot({example_variable})", "Boxplot"),
    )
    context: dict[str, object] = {
        "desmos_series": rows,
        "desmos_commands": [
            {"expression": expression, "description": description}
            for expression, description in commands
        ],
    }

    api_key = settings.DESMOS_API_KEY
    if not api_key:
        return context

    expressions: list[dict[str, object]] = list(
        {
            "id": f"stellar-data-{position}",
            "latex": row["expression"],
            "color": "#0e717a",
        }
        for position, row in enumerate(rows, start=1)
    )
    context["desmos_config"] = {
        "apiUrl": f"{DESMOS_API_BASE}?{urlencode({'apiKey': api_key})}",
        "calculatorOptions": {
            "expressions": True,
            "keypad": True,
            "settingsMenu": True,
            "notes": True,
            "pasteTableData": True,
            "distributions": True,
            "autosize": True,
        },
        "expressions": expressions,
        "hasData": bool(rows),
    }
    return context
