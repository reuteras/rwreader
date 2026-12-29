# CLAUDE.md - Project Information for rwreader

## Project Overview

**rwreader** is a terminal-based user interface (TUI) application for accessing and managing your Readwise Reader library. Built using the Textual framework, it provides a clean, keyboard-driven interface for browsing, reading, and organizing articles from the command line.

## Architecture & Technology Stack

- **Language**: Python 3.11+
- **Main Framework**: Textual (for TUI)
- **Build System**: uv for dependency management and build
- **Configuration**: TOML-based configuration files
- **API Integration**: Custom Readwise API client
- **Package Management**: uv with lock file

## Project Structure

```bash
src/rwreader/
├── main.py                 # Main entry point and CLI setup
├── config.py               # Configuration handling with 1Password CLI support
├── client.py               # Readwise API client with caching
├── cache.py                # Caching functionality
├── index.py                # Local SQLite index of document metadata
├── sync.py                 # Pacing and progress of index syncs
├── exceptions.py           # API and application errors
├── ui/
│   ├── app.py              # Application class and global key bindings
│   ├── styles.tcss         # Stylesheet
│   ├── screens/            # Category list, article list, reader, dashboard, prompts
│   └── widgets/            # Markdown viewer with link handling
└── utils/
    ├── extractors.py          # Links, attachments, code blocks, IOCs, references
    ├── highlight_manager.py   # Highlights via the readwise CLI
    ├── markdown_converter.py  # Article content formatting
    ├── moves.py               # Bulk moves and undo
    ├── tags.py                # Tag editing
    └── ui_helpers.py          # UI utility functions
```

## Key Features

- **Stacked screens**: Category list, article list, article reader
- **Search, sorting and tag filtering**: Based on the local index
- **Bulk moves, undo and tag editing**
- **Progressive loading**: Initial 20 items with load-more functionality
- **Article management**: Move between Inbox, Later, Shortlist, Archive
- **Link extraction**: Extract and interact with article links
- **Browser integration**: Open articles/links in default browser
- **1Password CLI support**: Secure token management
- **Keyboard-driven navigation**: Vim-like shortcuts
- **Dark/light theme support**

## Configuration

- **Config file**: `~/.config/rwreader/config.toml`
- **Main sections**: `[general]`, `[readwise]`, `[display]`, `[export]`
- **1Password integration**: Token can use `op read` commands
- **Logging**: Located in `~/.cache/rwreader/logs/rwreader.log`

## Entry Points & Commands

- **Main command**: `rwreader` (defined in pyproject.toml scripts)
- **Config creation**: `rwreader --create-config PATH`
- **Version**: `rwreader --version`
- **Debug logging**: `rwreader --debug` or `rwreader --info`

## Development Commands

Based on pyproject.toml analysis:

### Code Quality & Formatting

```bash
# Linting and formatting (using ruff)
uv run ruff check .                    # Lint code
uv run ruff format .                   # Format code
uv run ruff check --fix .              # Auto-fix linting issues

# Type checking (mypy is configured)
uv run mypy src tests

# Install with development dependencies
uv sync
```

### Testing

Automated tests (pytest) covering client, cache, index, extractors, dashboard, config, and UI. See [TESTING_AUTOMATED.md](TESTING_AUTOMATED.md) for the automated suite and [TESTING.md](TESTING.md) for manual QA scenarios.

```bash
uv run pytest
```

### Running & Development

```bash
# Install and run
uv sync                        # Install in editable mode
uv run rwreader                # Run the application

# Development server (Textual has dev tools)
uv run textual run --dev src/rwreader/main.py    # Run with Textual dev tools
```

## Key Dependencies

- **textual**: TUI framework
- **httpx2**: HTTP client
- **requests**: Direct calls to the Readwise API
- **rich**: Rich text and formatting
- **python-dotenv**: Environment variables
- **markdownify**: HTML to Markdown conversion
- **readwise-api**: Custom Readwise API (from git source)

## Development Dependencies

- **ruff**: Linting and formatting
- **textual-dev**: Textual development tools
- **pytest** and **mypy**: Tests and type checking

## Important Notes for Development

### Code Style

- **Ruff configuration**: Extensive linting rules including Pylint, pyflakes, isort, pydocstyle
- **Line length**: 88 characters (Black-compatible)
- **Target Python**: 3.11+
- **Docstring style**: Google format
- **Type hints**: Required (`disallow_untyped_defs = true`)

### Key Files to Understand

1. **src/rwreader/ui/screens/article_list.py**: Article lists: moving, selecting, sorting, filtering
2. **src/rwreader/ui/screens/article_reader.py**: Reader: content, navigation, highlights
3. **src/rwreader/client.py**: API client, caching and index sync
4. **src/rwreader/index.py**: Local index used by search, sorting, filters and the dashboard
5. **src/rwreader/config.py**: Configuration management with 1Password CLI support

### Architecture Patterns

- **Progressive loading**: Articles load in batches with "load more" functionality
- **Stacked screens**: Category list → article list → article reader, each its own Textual screen with its own key bindings
- **Background work**: API calls run in Textual workers so the UI stays responsive
- **Event-driven UI**: Textual event handling for keyboard shortcuts
- **Caching**: Client-side caching for API responses
- **Error handling**: Comprehensive error handling with user notifications

### Keyboard Shortcuts

Defined in `BINDINGS` in `ui/app.py` (global) and in each screen. When changing
them, also update `ui/screens/help.py` and the tables in README.md.

### Security Considerations

- Token handling via 1Password CLI (`op read` commands)
- No hardcoded credentials
- Logging configured to avoid sensitive data

### Typical Development Workflow

1. **Setup**: `uv sync`
2. **Code**: Edit in src/rwreader/
3. **Format**: `uv run ruff format .`
4. **Lint**: `uv run ruff check --fix .`
5. **Test**: `uv run pytest`, and try it with `uv run rwreader --debug`
6. **Type check**: `uv run mypy src tests` (CI checks both)

This is a well-structured Python TUI application with modern development practices, comprehensive error handling, and a clean architecture suitable for CLI-based article management.
