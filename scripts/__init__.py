"""Load SOLIDWORKS helpers and COM dependencies on demand."""
from importlib import import_module

_EXPORTS = {
    "connect_solidworks": "sw_connect", "deg": "sw_connect", "mm": "sw_connect",
    "new_document": "sw_connect", "open_document": "sw_connect", "save_document": "sw_connect",
    "run_preflight": "sw_preflight",
    "SolidWorksSession": "sw_session", "session": "sw_session",
}
__all__ = list(_EXPORTS)


def __getattr__(name):
    """Resolve legacy imports only when the corresponding capability is used."""
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(name)
    value = getattr(import_module("." + module, __name__), name)
    globals()[name] = value
    return value
