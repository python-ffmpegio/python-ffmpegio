from __future__ import annotations

import logging
import os
import re
from importlib import import_module
from typing import Any, Literal

import pluggy

from . import hookspecs
from .._typing import MediaType

logger = logging.getLogger(__name__)
logger.addHandler(logging.NullHandler())


__all__ = ["get_hook", "initialize"]

pm = pluggy.PluginManager("ffmpegio")
pm.add_hookspecs(hookspecs)


def _try_register_builtin(plugin_name: str, reregister: bool = False) -> str | None:
    module_package, module_name = plugin_name.rsplit(".", 1)
    try:
        module = import_module(f".{module_name}", module_package)
    except (ModuleNotFoundError, ImportError):
        logger.info(
            "Skip importing %s builtin-plugin module, likely missing dependency",
            module_name,
        )
    else:
        registered = pm.has_plugin(plugin_name)
        if not reregister and registered:
            return
        if registered:
            pm.unregister(module)
        name = pm.register(module)
        logger.info("registered %s builtin-plugin module", name)
        return name


def register(plugin: object, name: str | None = None) -> str | None:
    """Register a plugin and return its name.

    :param plugin: Plugin object
    :param name: The name under which to register the plugin. If not specified,
                 a name is generated using get_canonical_name().
    :returns: The plugin name. If the name is blocked from registering, returns None.

    If the plugin is already registered, raises a ValueError.
    """
    return pm.register(plugin, name)


def unregister(name: str) -> Any | None:
    """Unregister a plugin.

    :param name: The name of the plugin to unregister .
    :returns: The plugin name. If the name is blocked from registering, returns None.

    If the plugin is already registered, raises a ValueError.
    """
    return pm.unregister(name)


def list_plugins() -> list[str]:
    """Get a list of the names of registered plugin"""
    return [pm.get_name(p) for p in pm.get_plugins()]


def use(name: Literal["read_numpy", "read_bytes", "read_pillow"] | str):
    """Select the plugin to use (among contentious plugins)

    :param name: The plugin to use. This can either be :code:`'read_numpy'`,
        :code:`'read_bytes'`, :code:`'read_pillow'`, or a custom plugin module name

        - :code:`"read_numpy"` - All the media readers to output a Numpy array.
            Also, reverts Numpy array input processing by
            all the writers to the default. Numpy must be
            installed for this plugin to be activated.
        - :code:`"read_bytes"` - All the media readers to output a dict with keys:
            :code:`"buffer"` (:py:type:`bytes`) of the retrieved data,
            :code:`"dtype"` (:py:type:`str`) Numpy dtype string of :code:`"buffer"`,
            and :code:`"shape"` (:py:type:`tuple` of :py:type:`int` s) the data array shape
            of :code:`"buffer"`
        - :code:`"read_pillow"` - All the video/image readers to output Pillow Image
            or a list of Pillow Images if the matching pixel format is found.
            Pillow must be installed for this plugin to be activated.

        If a custom plugin name is given, it must be in the form:
        :code:`"plugin://my.plugin.name"`.

    The reader plugins are checked in the reverse registration order. So, :py:func:`use()`
    maybe called twice to set the backup conversions. For example: 
    
    .. code-block:: Python

      use('read_numpy')
      use('read_pillow')

    outputs video frames as Pillow Images if possible. Otherwise, NumPy array
    is used for the unsupported video formats or for audio samples.

    """

    if name == "read_numpy":
        _try_register_builtin("ffmpegio.plugins.rawdata_numpy", True)
    elif name == "read_bytes":
        _try_register_builtin("ffmpegio.plugins.rawdata_bytes", True)
    elif name == "read_pillow":
        _try_register_builtin("ffmpegio.plugins.rawdata_pillow", True)
    else:
        matched_name = re.search(r"^plugin://(.+)$", name)
        if matched_name is None:
            raise ValueError(f'{name=} must follow "plugin://my.plugin.name" format')
        plugin = pm.get_plugin(matched_name)
        if plugin is None:
            raise ValueError(f"Requested plugin ({name=}) has not been registered")
        pm.unregister(plugin)
        pm.register(plugin)


def using(
    media_type: MediaType,
) -> Literal["read_numpy", "read_bytes", "read_pillow"] | str:
    """Returns the current rawdata primary read mode

    :param media_type: Specifies the target media stream type
    :type media_type: MediaType
    :returns: the name of the plugin currently selected

    """

    name = "bytes_to_audio" if media_type == "audio" else "bytes_to_video"
    read_plugin = pm.subset_hook_caller(name, ()).get_hookimpls()[-1].plugin_name

    return {
        "ffmpegio.plugins.rawdata_numpy": "read_numpy",
        "ffmpegio.plugins.rawdata_bytes": "read_bytes",
        "ffmpegio.plugins.rawdata_pillow": "read_pillow",
    }.get(read_plugin, read_plugin)


def initialize():
    """initilaize manager and load builtin plugins"""

    _try_register_builtin("ffmpegio.plugins.finder_syspath")

    if os.name == "nt":
        for name in ["finder_win32"]:
            _try_register_builtin(f"ffmpegio.plugins.{name}")

        from .devices import dshow

        pm.register(dshow)

    for name in [
        "rawdata_bytes",
        "finder_static",
        "finder_ffdl",
        "rawdata_mpl",
        "rawdata_pillow",
        "rawdata_numpy",
    ]:
        _try_register_builtin(f"ffmpegio.plugins.{name}")

    # load all ffmpegio plugins found in site-packages
    pm.load_setuptools_entrypoints("ffmpegio")


def get_hook():
    return pm.hook
