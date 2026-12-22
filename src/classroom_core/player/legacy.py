"""Kompatibilitätsalias für den Legacy-Player-Adapter."""

import sys
from ..plugin_adapters.player import legacy as _adapter

sys.modules[__name__] = _adapter
