# rwreader - Readwise Reader TUI

<p align="center">
  <img src="assets/logo.svg" width="160" alt="rwreader logo">
</p>

A modern, keyboard-driven terminal user interface (TUI) for [Readwise Reader](https://readwise.io/reader). Built with [Textual](https://github.com/Textualize/textual), `rwreader` lets you efficiently browse, read, and manage your saved articles from the command line.

## Features

- **Browse Library**: Navigate your entire Readwise Reader library with smooth keyboard controls
- **Multiple Views**: Organize articles by Inbox, Later, Shortlist, Feed, and Archive categories
- **Local Index**: A small SQLite index of document metadata (tags, categories, sites, word counts) kept in sync as you browse
- **Search**: Press `/` to search titles, authors, sites, tags and summaries in the local index
- **Bulk Moves and Undo**: Select articles with `x` and move them together; undo moves with `z`
- **Sort and Filter**: Sort lists by age or length with `S` and filter them by tag with `t`
- **Tag Editing**: Add, remove and create tags with `T`, for one article or all selected ones
- **Dashboard**: Library overview, inbox aging, all sources and top tags, each with drill-down into a filtered article list
- **Read Articles**: Display formatted article content with syntax highlighting
- **Vim-style Navigation**: Use j/k for navigation, with arrow keys as fallback
- **Link Management**: Extract, save, and share article links to Readwise
- **Extract Menu**: Pull links, attachments, code blocks, indicators of compromise and references out of an article
- **1Password Integration**: Securely store and retrieve your Readwise API token via 1Password CLI
- **Dark/Light Themes**: Toggle between dark and light mode on the fly
- **Progressive Loading**: Efficient loading with "Load More" functionality
- **Offline Caching**: Smart caching reduces unnecessary API calls

## Installation

### Prerequisites

- [uv](https://docs.astral.sh/uv/)
- Python 3.11.5+
- Readwise Reader account with API token
- (Optional) [1Password CLI](https://developer.1password.com/docs/cli) for secure credential management

### Install

```bash
uv tool install git+https://github.com/reuteras/rwreader
```

Upgrade with `uv tool upgrade rwreader`. Installing with `pip` doesn't work,
because `rwreader` needs a [fork of readwise-api](https://github.com/reuteras/readwise-api)
that isn't on PyPI.

## Quick Start

### 1. Create configuration file

Create `~/.config/rwreader/config.toml`:

```toml
[readwise]
token = "your_readwise_token"

[display]
default_theme = "dark"
```

### 2. Run the application

```bash
rwreader
```

## Configuration

### Full configuration example

```toml
[general]
# Local SQLite index of document metadata (default: enabled)
index_enabled = true
# index_path = "~/.cache/rwreader/index.db"

[readwise]
# Your Readwise Reader API token
# Can use "op read op://vault/item/field" for 1Password integration
token = "your_token_here"

[display]
# Theme: "dark" or "light" (default: "dark")
default_theme = "dark"

# Maximum article text width in characters (default: 80, 0 = full window width)
reading_width = 80

[export]
# Where files downloaded from article links are stored (default: ~/Downloads)
download_folder = "~/Downloads"
```

### 1Password CLI Integration

Store your Readwise token securely in 1Password:

```toml
[readwise]
# 1Password CLI will be called with this command
token = "op read op://Personal/Readwise/credential"
```

Ensure 1Password CLI is installed and authenticated:

```bash
op signin my.1password.com user@example.com
```

### Environment Variables

You can also set the token via environment variable. It is used when the
configuration file has no token (or still has the placeholder):

```bash
export READWISE_TOKEN="your_token_here"
rwreader
```

## Keyboard Shortcuts

Press `?` in the app for the full help.

### Everywhere

| Key                 | Action                 |
|---------------------|------------------------|
| `/`                 | Search the library     |
| `?`                 | Show/hide help         |
| `d`                 | Toggle dark/light mode |
| `q`                 | Quit                   |
| `Esc` / `Backspace` | Go back                |

### Category List

| Key       | Action                         |
|-----------|--------------------------------|
| `j` / `k` | Move down / up (or arrow keys) |
| `Enter`   | Open category                  |
| `v`       | Open library dashboard         |
| `,`       | Refresh                        |

### Article List

| Key       | Action                            |
|-----------|-----------------------------------|
| `j` / `k` | Move down / up (or arrow keys)    |
| `Enter`   | Read article                      |
| `x`       | Select for bulk moves and tagging |
| `S`       | Change sort order                 |
| `t`       | Filter by tag                     |
| `u`       | Show unread only                  |
| `Space`   | Load more articles                |
| `,`       | Refresh                           |

### Article Reader

| Key                 | Action                                                    |
|---------------------|-----------------------------------------------------------|
| `j` / `k`           | Scroll down / up                                          |
| `g` / `G`           | Go to top / bottom                                        |
| `J` / `K`           | Next / previous article                                   |
| `Ctrl+J` / `Ctrl+K` | Move to next / previous paragraph                         |
| `h`                 | Highlight paragraph (needs the `readwise` CLI)            |
| `Ctrl+L`            | Show links (Enter opens, `S` saves all to Readwise)       |
| `Ctrl+E`            | Extract links, attachments, code blocks, IOCs, references |

### Article Actions

These work in both the article list and the reader.

| Key | Action                  |
|-----|-------------------------|
| `a` | Move to Archive         |
| `l` | Move to Later           |
| `i` | Move to Inbox           |
| `s` | Move to Shortlist       |
| `z` | Undo last move          |
| `T` | Edit tags               |
| `U` | Toggle read/unread      |
| `D` | Delete article          |
| `o` | Open in Readwise Reader |
| `O` | Open original source    |

## Development

### Setup

```bash
# Clone and navigate to directory
git clone https://github.com/reuteras/rwreader.git
cd rwreader

# Create a virtual environment with dev dependencies
uv sync
```

### Running Tests

```bash
uv run pytest
```

### Code Quality

```bash
# Format code
uv run ruff format .

# Lint and auto-fix
uv run ruff check --fix .

# Type checking
uv run mypy src tests
```

### Running in Development

```bash
# Standard mode
uv run rwreader

# Debug mode with verbose logging
uv run rwreader --debug

# With specific log level
uv run rwreader --info
```

## Architecture

The application shows one screen at a time:

1. **Category List**: Categories with article counts
2. **Article List**: Articles in the selected category
3. **Article Reader**: Full article content with formatting

`Enter` goes one level deeper and `Esc` goes back. Search results and dashboard
rows open as article lists too.

### Key Components

- **TUI Framework**: Textual for terminal UI
- **API Client**: Custom Readwise API client with caching
- **Markdown Rendering**: Rich text formatting for article content
- **Configuration**: TOML-based config with 1Password support

## Troubleshooting

### "Invalid or expired token"

- Verify your Readwise token is correct
- Check 1Password CLI is authenticated: `op signin`
- Ensure token has Reader API access in Readwise settings

### "No articles loading"

- Check your internet connection
- Press `,` to refresh
- Check logs: `rwreader --debug 2>&1 | tail -f ~/.cache/rwreader/logs/rwreader.log`

### Configuration file not found

- Create `~/.config/rwreader/config.toml` with required fields
- Use `rwreader --create-config PATH` to generate a template

## License

MIT License - see [LICENSE](LICENSE) file for details

## Contributing

Contributions are welcome! Please feel free to submit pull requests.

## Acknowledgements

- [Readwise](https://readwise.io) - For Reader service and API
- [Textual](https://github.com/Textualize/textual) - For the excellent TUI framework
- [1Password CLI](https://developer.1password.com/docs/cli) - For secure credential management

## Support

For issues and feature requests, please use [GitHub Issues](https://github.com/reuteras/rwreader/issues).
