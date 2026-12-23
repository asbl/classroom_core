"""Kompatibilitätszugriff auf die registrierten LTI-Integrationen.

Die Moodle-Routen liegen in :mod:`classroom_core.plugin_adapters.lti.moodle`.
Bestehende Importe von ``register_lti`` und den LTI-Primitiven bleiben gültig.
"""

from . import lti_core
from .lti_core import (
    ANONYMOUS,
    LEARNER,
    TEACHER,
    JwksCache,
    LaunchError,
    NonceStore,
    open_sealed,
    seal,
    verify_launch,
)
from .plugin_adapters.lti import register_lti
from .plugin_adapters.lti.moodle import KLASSE_RE, LOG, SECURITY_HEADERS

__all__ = [
    "ANONYMOUS",
    "KLASSE_RE",
    "LEARNER",
    "LOG",
    "SECURITY_HEADERS",
    "TEACHER",
    "JwksCache",
    "LaunchError",
    "NonceStore",
    "lti_core",
    "open_sealed",
    "register_lti",
    "seal",
    "verify_launch",
]


def __getattr__(name: str):
    """Reicht weitere frühere Modulattribute an den Moodle-Adapter durch."""
    from .plugin_adapters.lti import moodle
    return getattr(moodle, name)
