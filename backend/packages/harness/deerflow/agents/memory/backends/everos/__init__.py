"""EverOS memory backend -- HTTP adapter over an EverOS 1.x memory service.

Drop-in for the memory factory: ``config.yaml::memory.manager_class: everos``
(the folder name is the backend name). See ``everos_manager.py`` for the
identity mapping and ``config.py`` for the knobs.
"""

from .everos_manager import EverOSMemoryManager

#: The :class:`~deerflow.agents.memory.manager.MemoryManager` subclass this
#: backend exposes. Discovered by the factory's ``_scan_backends`` drop-in
#: mechanism under the folder name ``everos``.
MANAGER_CLASS = EverOSMemoryManager
