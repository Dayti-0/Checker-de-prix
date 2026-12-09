"""User-facing (French) error messages for the API."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

HTTP_ERRORS = {
    400: "Requête invalide.",
    401: "Authentification requise.",
    403: "Accès refusé.",
    404: "Ressource introuvable.",
    405: "Méthode non autorisée.",
    413: "Requête trop volumineuse.",
    415: "Format de requête non pris en charge.",
    429: "Trop de requêtes, patientez quelques secondes.",
    500: "Erreur interne, réessayez plus tard.",
    503: "Service momentanément indisponible.",
}

_LOCATIONS = ("query", "path", "body", "header", "cookie")

FIELD_LABELS = {
    "q": "recherche",
    "query": "produit",
    "postal_code": "code postal",
    "stores": "enseignes",
    "refresh": "rafraîchir",
    "lat": "latitude",
    "lon": "longitude",
    "items": "liste de courses",
    "quantity": "quantité",
    "product_id": "identifiant produit",
}

_HINTS = {"postal_code": " (5 chiffres attendus)"}


def _plural(count: Any, word: str) -> str:
    return f"{count} {word}{'s' if isinstance(count, int) and count > 1 else ''}"


def validation_message(error: Mapping[str, Any]) -> str:
    """Translate one pydantic / FastAPI validation error into French."""
    loc = list(error.get("loc") or ())
    where = loc.pop(0) if loc and loc[0] in _LOCATIONS else None
    field = next((part for part in reversed(loc) if isinstance(part, str)), None)
    if field is None:
        label = "corps de la requête" if where == "body" else "paramètre"
    else:
        label = FIELD_LABELS.get(field, field)
    ctx = error.get("ctx") or {}
    kind = str(error.get("type", ""))
    name = f"« {label} »"

    if kind == "value_error":  # our own validators already speak French
        return str(error.get("msg", "")).removeprefix("Value error, ")
    if kind == "missing":
        return f"{name} est obligatoire"
    if kind == "string_too_short":
        minimum = ctx.get("min_length", 1)
        if minimum == 1:
            return f"{name} ne doit pas être vide"
        return f"{name} : {_plural(minimum, 'caractère')} minimum"
    if kind == "string_too_long":
        return f"{name} : {_plural(ctx.get('max_length'), 'caractère')} maximum"
    if kind == "string_pattern_mismatch":
        return f"{name} : format invalide{_HINTS.get(field or '', '')}"
    if kind == "too_short":
        return f"{name} : {_plural(ctx.get('min_length'), 'élément')} minimum"
    if kind == "too_long":
        return f"{name} : {_plural(ctx.get('max_length'), 'élément')} maximum"
    if kind in ("greater_than_equal", "greater_than"):
        return f"{name} : valeur minimale {ctx.get('ge', ctx.get('gt'))}"
    if kind in ("less_than_equal", "less_than"):
        return f"{name} : valeur maximale {ctx.get('le', ctx.get('lt'))}"
    if kind in ("int_parsing", "int_type", "int_from_float", "float_parsing", "float_type"):
        return f"{name} : nombre attendu"
    if kind in ("bool_parsing", "bool_type"):
        return f"{name} : true ou false attendu"
    if kind == "json_invalid":
        return "corps de la requête : JSON invalide"
    return f"{name} : valeur invalide"


def validation_detail(errors: Iterable[Mapping[str, Any]]) -> str:
    messages = list(dict.fromkeys(m for m in map(validation_message, errors) if m))
    return "Paramètres invalides : " + "; ".join(messages) + "."
