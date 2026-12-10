# Margin

Margin is a local-first, AI-assisted English periodical reading workstation. It combines close reading, paragraph translation, language analysis, active practice, vocabulary review, annotations, exams, and progress tracking in one application.

The project is designed to run only on the user's machine. Model credentials are sent to the local service and then forwarded directly to the OpenAI-compatible endpoint configured by the user; article data and learning records are not uploaded by Margin.

## Quick Start

Requirements:

- Python 3.11 or newer
- macOS, or Windows with Git Bash / MSYS2 / Cygwin
- Node.js 18 or newer only when running browser tests

The study renderer and offline Collins browser indexes are bundled in the
repository. No Codex skill, local skill directory, or host-specific resource
needs to be installed.

Start the local workstation:

```bash
bash ./launch.sh start
```

Open `http://127.0.0.1:8765`.

Other launcher commands:

```bash
bash ./launch.sh status
bash ./launch.sh restart
bash ./launch.sh stop
```

Running `bash ./launch.sh` without an action opens the interactive menu.
On Windows, run the commands from Git Bash. The launcher detects Windows
processes and uses the built-in Windows networking tools automatically.

The server can still be started directly for diagnostics:

```bash
python3 study_workbench/server.py --host 127.0.0.1 --port 8765
```

## Sample Article

[samples/the-quiet-advantage-of-reading-slowly.md](samples/the-quiet-advantage-of-reading-slowly.md) is an original English sample article for testing the article import and analysis workflow. It contains no third-party article text or personal learning data.

## Configuration

Add an OpenAI-compatible model from the application settings page. Margin does not ship with a provider URL, model name, or API key preset.

The integrated study runtime is stored at:

```text
study_workbench/skill/english-periodical-study
```

Keep this directory with the project when copying or packaging Margin. Python
and browser launch settings remain configurable, but study rendering does not
search the user's home directory or Codex installation.

## Data and Privacy

- Runtime articles, learning records, backups, jobs, and credentials are excluded from Git.
- API keys can be kept in session storage, macOS Keychain, or memory only.
- The server binds to `127.0.0.1` by default and rejects non-local hosts and origins.

Detailed feature, architecture, and API documentation is available in [study_workbench/README.md](study_workbench/README.md).

## Tests

```bash
cd study_workbench
npm ci
npm test
```

The suite covers Python services, browser interactions, accessibility, API contracts, data safety, search, annotations, and question-answering behavior.
