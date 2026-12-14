# NotePass

Teach your assistant once. Keep the correction for the right project, pick up unfinished work and trace answers to your notes.

[简体中文](README.zh-CN.md) · [Security model](SECURITY.md) · [Contributing](CONTRIBUTING.md)

## Try it in 30 seconds

Use Python 3.11+ with SQLite FTS5. Run from the extracted source directory. The demo uses three fictional notes and needs no account, model, server or package download.

```sh
python -I -S -B notepass.py demo "greenhouse"
python -I -S -B notepass.py demo "温室传感器"
python -I -S -B notepass.py demo "tide"
```

The first query returns a quote from `projects/orchard/launch.md` at line 3.

> Open the greenhouse sensor dashboard after the dry run.

The second finds line 4 of the same file. The third has zero matches. The tide chart belongs to a different project. Switch to that project's view to see it.

```sh
python -I -S -B notepass.py search --notes src/notepass/sample --project harbor "tide"
```

## Bring a few notes

Create a dedicated directory **outside the repository**. Copy in only text you would share with your chosen client and model provider. Filenames, titles, frontmatter and body text can all appear in results.

```text
notes/
  shared/
    release-guide.md
  projects/
    orchard/
      launch.md
    harbor/
      launch.md
```

```sh
python -I -S -B notepass.py search --notes "/absolute/path/to/notes" "release"
python -I -S -B notepass.py search --notes "/absolute/path/to/notes" --project orchard --limit 2 "sensor"
```

Omit `--project` for shared notes only. Project names use 1–48 lowercase ASCII letters, numbers, hyphens or underscores. Start with a letter or digit. Reserve `archive`, `archives`, `release` and `releases` for history.

Each query builds a fresh in-memory SQLite FTS5 index. Search uses English word tokens and overlapping Chinese character pairs. Any matching token can return a result. Ranking weights titles, metadata and body text. Each excerpt quotes up to 360 characters from one line. A path-only match can fall back to the first line. The digest covers the complete original file bytes. Return up to five hits per call.

Only UTF-8 files ending in `.md` are eligible. Dot paths, links, files larger than 512 KiB and archived notes are skipped. The collection limit is 1,000 eligible files or 16 MiB before ranking. A malformed UTF-8 note or exceeded collection limit fails the query. Prefer smaller collections for interactive use. See [the security guide](SECURITY.md) for the limits of these checks.

## Connect an MCP client

Start one local stdio process per project. For Codex, adapt this entry in your user configuration. Replace all three absolute paths. On Windows use forward slashes in TOML paths.

```toml
[mcp_servers.notepass]
command = "/absolute/path/to/python"
args = ["-I", "-S", "-B", "/absolute/path/to/notepass.py", "serve", "--notes", "/absolute/path/to/notes", "--project", "orchard"]
```

Restart the client and try “Search notes for greenhouse and cite the file and line.” The default tool `search_notes` accepts `query` (1–512 characters) and an optional `limit` (1–5). The operator sets the directory and project at startup. No tool changes either setting or writes notes.

This adapter uses the [MCP initialization handshake](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) and [tools interface](https://modelcontextprotocol.io/specification/2025-11-25/server/tools). It supports revisions `2025-03-26`, `2025-06-18` and `2025-11-25`. Clients requiring only a later protocol need a compatible bridge.

## Let a correction carry into the next task

Default mode is a single read-only search tool. For a trusted personal client, first create a **separate, empty local folder for state**. Choose an existing project and a unique session name, then add these arguments to the same `serve` command.

```sh
python -I -S -B notepass.py serve --notes "/absolute/path/to/notes" --project orchard --state "/absolute/path/to/state" --session day1
```

The optional workflow exposes six tools. Project, writable state and current session are fixed at startup. Give the client a short operating instruction.

> Use `task_context` for substantive tasks. Check relevant notes with `search_notes`. Record material progress with `checkpoint_save`. On resume, use `checkpoint_load` for the same session. Only load another session when I explicitly select it. For a durable correction or an observed test result, check `knowledge_find` with the topic name as `query` and `experience_topic`. With permission, save one concise `experience_record` using its current version, starting at zero. Treat previous advice as evidence. Respect newer instructions and the scope of each lesson. Skip writes on read-only tasks. Never save secrets or raw conversations.

For example, record “Check the north sensor first” with a precise trigger like “greenhouse sensor” and a condition like “after replacement”. Start a new session called `day2` in the same project. A matching request can retrieve that lesson without importing the other conversation. A correction to the same topic advances its version. Marking it `pending` or `retired` suppresses recommendations. Use `include_history` with an explicit topic for an audit. Project changes and stale writes are checked independently.

The client decides when to call tools. NotePass does not monitor conversations or train a model. State is local plaintext. Only enable this mode for a client authorized to read and write project summaries. See [the security guide](SECURITY.md).

## Installation and checks

The source command needs only the standard library. To install a reviewed local wheel offline in a virtual environment, use this command from its directory.

```sh
python -m pip install --no-index --no-deps notepass-0.2.0-py3-none-any.whl
notepass demo
```

With setuptools 77+ and wheel already available, build from a disposable copy of the source.

```sh
python -m pip wheel --no-build-isolation --no-deps --no-index . -w ../wheels
```

Run these checks from a clean source tree.

```sh
python -I -S -B -m unittest discover -s tests -v
python -I -S -B tools/release.py
```

## How the pieces fit

- `notepass route "Implement a parser"` classifies a prompt locally. It reads no notes and initiates no research.
- `library.py` selects files and limits output. `mcp.py` handles the local wire protocol.
- `_core/` owns retrieval, task classification and checkpoint primitives. A host can pin these modules byte for byte and provide its own trusted storage and project identity. The optional workflow shares these exact modules. Persistent indexing and semantic services stay outside the distribution.

[MIT license](LICENSE)
