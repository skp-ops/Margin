"""SQLite-backed learning state for the local study workbench.

The browser may keep a cache for offline use, but this store is the durable
source of truth for article progress, practice attempts, activity events, and
vocabulary mastery. Every append-only operation has an idempotency key so
retrying a failed request cannot inflate learning statistics.
"""

from __future__ import annotations

from workbench.learner.db import _DbMixin
from workbench.learner.events import _EventsMixin
from workbench.learner.migration import _MigrationMixin
from workbench.learner.progress import _ProgressMixin
from workbench.learner.state_helpers import LearningStateError


class LearningStateStore(_DbMixin, _EventsMixin, _ProgressMixin, _MigrationMixin):
    """Thread-safe access to ``data/learning/workbench.db``."""

