"""Live loops. Phase 8: shadow trading (signals + risk decisions + paper fills, never sends)."""
from .shadow import PaperBook, ShadowRunner, WatchItem, load_watchlist

__all__ = ["PaperBook", "ShadowRunner", "WatchItem", "load_watchlist"]
