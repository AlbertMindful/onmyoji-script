"""Public façade for the free-form Chinese natural language -> `.oas` DSL translator.

Implementation modules live under `onmyoji.dsl_nl`:
- `models.py`    — colloquial normalization, clause splitting, intent dataclasses
- `parser.py`    — modifier/action/residual extractors & discourse state machine
- `clarifier.py` — ambiguity detection, confirmation popups, answer application
- `renderer.py`  — `.oas` / Chinese rendering, summaries, `translate_natural_language`
"""

from __future__ import annotations

from onmyoji.dsl_nl import (
    clarifier as _clarifier,
    models as _models,
    parser as _parser,
    renderer as _renderer,
)
from onmyoji.dsl_nl.models import ActionIntent, ParsedIntent, RuleIntent  # noqa: F401
from onmyoji.dsl_nl.renderer import (  # noqa: F401
    _NO_INTENT_PROMPTS,
    translate_natural_language,
)


def __getattr__(name: str):
    """Forward private helper lookups to `onmyoji.dsl_nl` submodules for compatibility."""
    for mod in (_renderer, _clarifier, _parser, _models):
        if hasattr(mod, name):
            return getattr(mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
