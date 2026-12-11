"""SQLite FTS5 full-text search index for the local study workbench."""

from __future__ import annotations

from workbench.search.documents import _DocumentsMixin
from workbench.search.errors import SearchIndexError
from workbench.search.query import _QueryMixin
from workbench.search.schema import _SchemaMixin
from workbench.search.state import _StateDocumentsMixin
from workbench.search.suggest import _SuggestMixin


class SearchIndex(_SchemaMixin, _DocumentsMixin, _StateDocumentsMixin, _QueryMixin, _SuggestMixin):
    """Full-text index over articles, notebook items, and attempt prompts."""

