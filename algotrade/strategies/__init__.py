"""Strategy library. Each strategy is a research hypothesis, not a proven edge."""
from .base import Strategy
from .library import REGISTRY

__all__ = ["Strategy", "REGISTRY"]
