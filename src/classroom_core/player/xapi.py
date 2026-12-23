"""Kompatibilitätsalias für den H5P/xAPI-Player-Adapter."""

import sys
from ..plugin_adapters.player import xapi as _adapter

sys.modules[__name__] = _adapter
