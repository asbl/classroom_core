"""Kompatibilitätsalias für die Format-Resolver der Player-Adapter."""

import sys
from ..plugin_adapters.player import catalog as _adapter

sys.modules[__name__] = _adapter
