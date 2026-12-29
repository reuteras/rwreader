# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.2.0] - 2026-12-29

Changes since 0.1.3.

### Added

- Shortlist as a fifth location: browse it from the category list and move
  articles there with `s` from the article list or reader
- Local SQLite index of document metadata at `~/.cache/rwreader/index.db`,
  updated as you browse and via an incremental sync; configurable through
  `[general] index_enabled` and `index_path`
- Document tags, category, notes, image URL, saved/moved timestamps and parent
  ID are now kept when converting API documents; tags are shown in the reader
  header
- `[export] download_folder` setting for link downloads
- Extract menu in the reader (`Ctrl+E`): links (HTML-aware, deduplicated,
  tracking parameters stripped), attachments to download, code blocks to copy
  or save, indicators of compromise (IPv4/IPv6, domains, URLs, emails, hashes,
  CVEs; defanged forms restored; copy or export as CSV/JSON) and references
  (DOI, arXiv, GitHub, RFC)
- `S` in any link list saves every listed link to Readwise after confirmation
- Library dashboard (`v` from the category list): tabbed Overview, Inbox
  aging, Sources and Tags views built on the local index, each row
  drilling into a filtered, read-only article list; `s` triggers a full
  sync so unbrowsed locations (e.g. Archive) are included in the counts
- Search (`/`): find articles by words in the title, author, site, tags or
  summary, using the local index
- Add, remove and create tags with `T`, for one article or all selected ones
- Sort article lists by age or length with `S`, and filter them by tag with `t`
- Undo moves with `z` in the article list and reader
- Bulk moves: select articles in a list with `x`, then move them together
- `[display] reading_width` now limits the article text width in the reader;
  set it to `0` to use the full window width
- Unread-only view (`u`) in the article list, covering the whole synced library
- Toggle an article between read and unread with `U`; opening an article marks
  it as read in Readwise
- Highlight the current paragraph with `h` in the reader and show existing
  highlights; requires the `readwise` CLI
- Open the original source URL with `O`
- Support for Python 3.14 and 3.15

### Changed

- The configuration file moved from `~/.rwreader.toml` to
  `~/.config/rwreader/config.toml`, and logs to `~/.cache/rwreader/logs`. The
  app tells you how to move an existing configuration file
- Article text is limited to 80 characters by default; see `reading_width`
- Python 3.11.5 or later is required
- Opening an article takes one API request instead of two, and the reader
  fetches the next article in the background so `J` usually opens it at once.
  This pauses while the library is syncing or after a rate limit

### Removed

- Settings that never had any effect: `cache_size`, `font_size` and the
  `[html_redownload]` section. They are ignored if still present

### Fixed

- Lists could show outdated articles after changing view
- The documented installation with `pip` gave an app that crashed at startup; the
  README now uses `uv`
- Network errors when opening an article were shown as "Article not found"
- Downloading a link would fail because the download folder was never read
  from configuration; downloads now run in the background and never overwrite
  existing files
- Saving a link to Readwise from the link list pushed a screen that did not
  exist and could never succeed
- Opening an article did not mark it as read when the `readwise` CLI was
  installed
- `default_theme` under `[display]`, as documented, was ignored; `[general]`
  still works
- The documented `READWISE_TOKEN` environment variable was ignored
- Authentication, rate limit and server errors when opening an article were
  shown as "Article not found" or as an article without content

## [0.1.1] - 2024-01-XX

### Added

- J/k vim-style navigation in content pane for scrolling article text
- Explicit key bindings to LinkableMarkdownViewer widget for better keyboard support
- Enhanced pyproject.toml with comprehensive classifiers for PyPI
- Improved documentation and configuration examples
- Python version specification (>=3.11,<3.14) to handle dependency constraints

### Fixed

- J/k navigation not working in content pane (now supports scroll-based widgets)
- Linting issues in test suite (magic values, import ordering)
- Missing docstrings in test modules
- Outdated keyboard shortcuts in documentation
- Python version requirement clarification (was 3.9+, now 3.11+)
- Import statement ordering in test configuration

### Changed

- Improved action handlers to support both list-based and scroll-based widgets
- Updated README with accurate and comprehensive keyboard shortcut documentation
- Enhanced keyboard shortcut tables with proper formatting
- Added troubleshooting section to documentation
- Improved 1Password CLI integration documentation

## [0.1.0] - 2024-01-XX

### Added

- Initial release of rwreader
- Three-pane TUI layout (Navigation, Articles, Content)
- Terminal user interface using Textual framework
- Integration with Readwise Reader API
- Article browsing across multiple categories (Inbox, Later, Feed, Archive)
- Article navigation and content viewing with markdown formatting
- Keyboard-driven interface with vim-style keybindings
- Dark/light theme support
- 1Password CLI integration for secure token storage
- Caching system to reduce API calls
- Progressive loading with "Load More" functionality
- Article metadata display
- Link extraction and management
  - Open links in browser
  - Save links for later
  - Add links to Readwise
- Configuration via TOML file
- Help system with keyboard shortcut reference
- Article deletion with confirmation
- Refresh functionality for updating library data
- Comprehensive error handling and logging
- Type hints throughout codebase
- Test infrastructure with pytest
- CI/CD with GitHub Actions
- Code quality checks with ruff linting

### Features

#### Navigation

- Move between articles with j/k or arrow keys
- Navigate between categories with J/K
- Jump directly to categories with I/F/L/A shortcuts
- Tab-based pane navigation
- Automatic focus management

#### Article Management

- Move articles between categories
- Delete articles with confirmation
- View article metadata (title, author, source, word count, etc.)
- Display reading progress
- Mark articles as read/unread (via status tracking)

#### Content Viewing

- Syntax-highlighted markdown rendering
- Article content with proper formatting
- Maximizable content pane for full-screen reading
- Word wrapping and configurable reading width
- Link highlighting and interaction

#### Configuration

- TOML-based configuration file
- Support for 1Password CLI credential management
- Customizable theme, font size, and reading width
- Cache size configuration
- Environment variable support for token

#### User Experience

- Responsive keyboard controls
- Dark and light theme toggle
- Smooth scrolling and navigation
- Loading indicators for long operations
- Background count updates for Feed and Later
- Smart caching to minimize network requests
- Error messages with helpful context

---

## Upcoming

### Planned Features

- Custom color schemes
- Plugin system for extending functionality
