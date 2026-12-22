"""Kompatibilitätsalias für gemeinsame Helper der Player-Adapter."""

import sys
from ..plugin_adapters.player import _shared as _adapter

sys.modules[__name__] = _adapter
