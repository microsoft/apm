"""Research oracle (#5838 L2): a module runs its body only when a name it exports is used.

Installed by the CLI entrypoint before any command import. Every pure-Python
module of APM and of its third-party dependencies (never the standard library,
never click) is created at import without executing its body. ``from m import
name`` binds a proxy that loads ``m`` the first time the name is used (called,
read, compared, subclassed, iterated...); after that every use forwards to the
real object. A module the command never uses costs no unmarshal and no body
execution. Names that may be caught (``...Error``) or compared by identity
(ALL_CAPS constants) load their module at once. Never shipped: an oracle for
the import floor of a local install.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import os
import sys
import sysconfig
import threading
import types

_LOCK = threading.RLock()
_LOADERS: dict[str, importlib.abc.Loader] = {}
# APM itself and the network, terminal-rendering and TOML stacks a local
# install should never need; everything else stays eager.
_DEFERRED_TOP = frozenset(
    {
        "apm_cli",
        "requests",
        "urllib3",
        "charset_normalizer",
        "idna",
        "certifi",
        "truststore",
        "rich",
        "pygments",
        "markdown_it",
        "mdurl",
        "tomlkit",
        "toml",
        "colorama",
    }
)
_EAGER_SUFFIXES = ("Error", "Exception", "Warning", "Exit", "Interrupt", "Abort")
_STDLIB = tuple(
    os.path.normcase(os.path.realpath(sysconfig.get_paths()[key])) + os.sep
    for key in ("stdlib", "platstdlib")
)
_IMPORT_SYSTEM_NAMES = frozenset(
    {"__path__", "__file__", "__cached__", "__loader__", "__package__", "__spec__", "__name__"}
)
_PLAIN = (importlib.machinery.SourceFileLoader, importlib.machinery.SourcelessFileLoader)


def _load(module: types.ModuleType) -> None:
    with _LOCK:
        if type(module) is not _DeferredModule:
            return
        object.__setattr__(module, "__class__", types.ModuleType)
        _LOADERS.pop(module.__name__).exec_module(module)


def _resolve(module: types.ModuleType, name: str):
    _load(module)
    try:
        return getattr(module, name)
    except AttributeError:
        return importlib.import_module(f"{module.__name__}.{name}")


class _DeferredModule(types.ModuleType):
    def __getattribute__(self, name):
        if name in ("__dict__", "__class__"):
            return types.ModuleType.__getattribute__(self, name)
        namespace = types.ModuleType.__getattribute__(self, "__dict__")
        if name in namespace:
            return namespace[name]
        if name in _IMPORT_SYSTEM_NAMES:  # set before the body runs, or never
            raise AttributeError(name)
        if name.startswith("__") and name.endswith("__"):
            _load(self)
            return getattr(self, name)
        if name.endswith(_EAGER_SUFFIXES) or (name.upper() == name and name[:1].isalpha()):
            return _resolve(self, name)
        return _NameProxy(self, name)

    def __setattr__(self, name, value):
        types.ModuleType.__setattr__(self, name, value)


class _NameProxy:
    __slots__ = ("_proxy_module", "_proxy_name", "_proxy_value")

    def __init__(self, module, name):
        object.__setattr__(self, "_proxy_module", module)
        object.__setattr__(self, "_proxy_name", name)

    def _target(self):
        try:
            return object.__getattribute__(self, "_proxy_value")
        except AttributeError:
            value = _resolve(
                object.__getattribute__(self, "_proxy_module"),
                object.__getattribute__(self, "_proxy_name"),
            )
            object.__setattr__(self, "_proxy_value", value)
            return value

    @property
    def __class__(self):
        return type(self._target())

    def __getattr__(self, name):
        return getattr(self._target(), name)

    def __setattr__(self, name, value):
        setattr(self._target(), name, value)

    def __call__(self, *args, **kwargs):
        return self._target()(*args, **kwargs)

    def __mro_entries__(self, bases):
        return (self._target(),)

    def __instancecheck__(self, obj):
        return isinstance(obj, self._target())

    def __subclasscheck__(self, cls):
        return issubclass(cls, self._target())

    def __get__(self, obj, objtype=None):
        target = self._target()
        getter = getattr(type(target), "__get__", None)
        return target if getter is None else getter(target, obj, objtype)


import operator as _op

_FORWARDS = {
    "__eq__": _op.eq,
    "__ne__": _op.ne,
    "__lt__": _op.lt,
    "__le__": _op.le,
    "__gt__": _op.gt,
    "__ge__": _op.ge,
    "__hash__": hash,
    "__bool__": bool,
    "__len__": len,
    "__iter__": iter,
    "__contains__": lambda t, x: x in t,
    "__getitem__": _op.getitem,
    "__setitem__": _op.setitem,
    "__delitem__": _op.delitem,
    "__str__": str,
    "__repr__": repr,
    "__format__": format,
    "__enter__": lambda t: t.__enter__(),
    "__exit__": lambda t, *a: t.__exit__(*a),
    "__add__": _op.add,
    "__radd__": lambda t, x: x + t,
    "__sub__": _op.sub,
    "__mul__": _op.mul,
    "__mod__": _op.mod,
    "__or__": _op.or_,
    "__ror__": lambda t, x: x | t,
    "__and__": _op.and_,
    "__rand__": lambda t, x: x & t,
    "__xor__": _op.xor,
    "__invert__": _op.invert,
    "__neg__": _op.neg,
    "__truediv__": _op.truediv,
    "__floordiv__": _op.floordiv,
    "__index__": _op.index,
    "__int__": int,
    "__float__": float,
    "__fspath__": os.fspath,
    "__reversed__": reversed,
    "__dir__": dir,
}


def _forward(function):
    def method(self, *args):
        return function(self._target(), *args)

    return method


for _name, _function in _FORWARDS.items():
    setattr(_NameProxy, _name, _forward(_function))


class _DeferredLoader(importlib.abc.Loader):
    def __init__(self, loader):
        self._loader = loader

    def __getattr__(self, name):  # get_resource_reader, get_filename, is_package, ...
        return getattr(self._loader, name)

    def create_module(self, spec):
        return self._loader.create_module(spec)

    def exec_module(self, module):
        with _LOCK:
            _LOADERS[module.__name__] = self._loader
            object.__setattr__(module, "__class__", _DeferredModule)


class _DeferredFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name.partition(".")[0] not in _DEFERRED_TOP:
            return None
        for finder in sys.meta_path:
            if finder is self or not hasattr(finder, "find_spec"):
                continue
            spec = finder.find_spec(name, path, target)
            if spec is not None:
                break
        else:
            return None
        origin = os.path.normcase(os.path.realpath(spec.origin or ""))
        if isinstance(spec.loader, _PLAIN) and not origin.startswith(_STDLIB):
            spec.loader = _DeferredLoader(spec.loader)
        return spec


def install() -> None:
    """Put the deferring finder first on ``sys.meta_path`` (idempotent).

    ``APM_RESEARCH_EAGER_IMPORTS=1`` keeps every import eager (the A/B control).
    """
    if os.environ.get("APM_RESEARCH_EAGER_IMPORTS") == "1":
        return
    if not any(isinstance(finder, _DeferredFinder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _DeferredFinder())
