"""Backend-neutral leaf utilities shared across the library and CLI layers.

Modules here depend only on low-level primitives (config I/O, stdlib) and must
never import the ``cli`` layer or heavy rendering deps like ``rich`` -- importing
them keeps library import paths (``DataFetcher``, backends, ``RemoteSession``)
free of CLI/presentation cost.
"""
