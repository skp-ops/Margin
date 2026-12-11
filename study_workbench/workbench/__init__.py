"""Margin study workbench runtime package.

Layering (enforced by tests/test_architecture.py):

    server.py -> workbench.api -> feature packages -> workbench.core

No module inside this package may import server.
"""
