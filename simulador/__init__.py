"""Motor financiero y energético de Simulador de Rehabilitación."""

from .catalog import get_catalog, get_presets
from .engine import run_simulation
from .optimizer import optimize_scenarios
from .report import generate_report

__all__ = [
    "get_catalog",
    "get_presets",
    "run_simulation",
    "optimize_scenarios",
    "generate_report",
]
