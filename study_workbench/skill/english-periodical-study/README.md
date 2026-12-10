# Bundled English Periodical Study Runtime

This directory is the self-contained study-page runtime used by Margin. It is
part of the project and does not depend on a Codex installation or a skill in
the user's home directory.

Runtime contents:

- `scripts/generate_html.py` builds the four-view study workspace.
- `scripts/collins_dict.py` parses custom MDX and SQLite dictionaries.
- `assets/study.js` and `assets/study.css` provide the browser behavior and styles.
- `dict/*.browser-index.js` supplies dynamic offline lookups through the local server.
- `dict/*.browser-index.json.gz` supplies embedded and streaming dictionary lookups.

When the renderer is maintained elsewhere, update these files together, run the
study workbench tests, and keep the browser-index JavaScript and gzip files
generated from the same dictionary source.
