"""Kompatibilitätsalias für die Player-Adapter-Registry."""

import sys
from ..plugin_adapters import player as _adapter

sys.modules[__name__] = _adapter
