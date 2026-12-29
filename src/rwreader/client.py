"""Client module for Readwise Reader using the improved v3 API with careful parameter handling."""

import datetime
import logging
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from http import HTTPStatus
from types import SimpleNamespace
from typing import Any, cast

import readwise
import requests
from readwise.api import ReadwiseError, ReadwiseReader
from readwise.model import Document, GetResponse

from .exceptions import (
    ArticleError,
    ReadwiseAPIError,
    ReadwiseAuthenticationError,
    ReadwiseRateLimitError,
    ReadwiseServerError,
)
from .index import DocumentIndex, tag_names
from .sync import AdaptivePacer, ProgressCallback, SyncProgress

logger: logging.Logger = logging.getLogger(name=__name__)

# Errors raised by readwise-api calls: API status errors, network failures and
# ValueError (bad parameters, invalid JSON, pydantic validation).
_API_ERRORS: tuple[type[Exception], ...] = (
    ReadwiseError,
    requests.RequestException,
    ValueError,
)
# API errors plus failures converting the returned documents.
_FETCH_ERRORS: tuple[type[Exception], ...] = (*_API_ERRORS, ArticleError)

_MAX_ARTICLE_ID_LENGTH = 100

# Most documents the API accepts in one bulk update
_BULK_UPDATE_SIZE = 50
_MIN_FALLBACK_CONTENT = 100

# Shortest pause in fetching articles ahead of time after a rate limit
_PREFETCH_PAUSE_SECONDS = 60.0

# Consecutive network/server failures tolerated by the index sync before it
# gives up (rate limits never count; they just slow the sync down).
_SYNC_MAX_FAILURES = 5

# Reader locations as used by the v3 API, keyed by the app's category names.
LOCATIONS: dict[str, str] = {
    "inbox": "new",
    "later": "later",
    "shortlist": "shortlist",
    "feed": "feed",
    "archive": "archive",
}


def _str_attr(document: Any, name: str) -> str:
    """Return a string attribute of a document, or empty string if absent/non-string."""
    value = getattr(document, name, None)
    return value if isinstance(value, str) else ""


def _article_content(raw: dict[str, Any]) -> dict[str, str]:
    """Pick the best content field from a document as returned by the API.

    Args:
        raw: Document from a ``/list/`` response.

    Returns:
        ``html_content`` or ``content`` mapped to the text, or an empty dict.
    """
    for field in ("html_content", "full_html"):
        if raw.get(field):
            return {"html_content": raw[field]}
    for field in (
        "content",
        "text",
        "article_text",
        "full_text",
        "html",
        "document",
        "body",
        "article_content",
    ):
        if isinstance(raw.get(field), str) and raw[field]:
            return {"content": raw[field]}
    # Last resort: the longest text field, if long enough to be worth showing
    longest = max(
        (
            value
            for field, value in raw.items()
            if isinstance(value, str) and field not in {"id", "title", "url"}
        ),
        key=len,
        default="",
    )
    return {"content": longest} if len(longest) > _MIN_FALLBACK_CONTENT else {}


# Retry configuration for handling server-side caching
RETRY_MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 0.5


async def create_readwise_client(token: str) -> "ReadwiseClient":
    """Create a ReadwiseClient instance asynchronously.

    Args:
        token: Readwise API token

    Returns:
        ReadwiseClient instance
    """
    return ReadwiseClient(token=token)


class ReadwiseClient:
    """Client for interacting with the Readwise Reader API with efficient caching."""

    def __init__(self, token: str, index: DocumentIndex | None = None) -> None:
        """Initialize the Readwise Reader client.

        Args:
            token: Readwise API token
            index: Optional local metadata index that fetched documents are
                written into as a side effect of every API call.
        """
        # Store token for API calls
        self.token: str = token

        # Optional local metadata index (see rwreader.index)
        self.index: DocumentIndex | None = index

        # Set token environment variable (required by readwise-api)
        os.environ["READWISE_TOKEN"] = token

        # Initialize category caches with pagination support
        self._category_cache: dict[str, dict[str, Any]] = {
            "inbox": {"data": [], "last_updated": 0, "complete": False},
            "feed": {"data": [], "last_updated": 0, "complete": False},
            "later": {"data": [], "last_updated": 0, "complete": False},
            "shortlist": {"data": [], "last_updated": 0, "complete": False},
            "archive": {
                "data": [],
                "last_updated": 0,
                "complete": False,
                "timeframe": "month",
            },
        }

        # Cache for individual articles
        self._article_cache: dict[str, dict[str, Any]] = {}

        # Articles being fetched, so opening one that is already being
        # prefetched waits for that request instead of sending another
        self._article_requests: dict[str, Future[dict[str, Any] | None]] = {}

        # No prefetching until this time.monotonic() value; set on rate limits
        self._prefetch_paused_until = 0.0

        # Cache expiry time (1 hour)
        self._cache_expiry = 3600

        # API request timeout (seconds)
        self._timeout = 30

        # Thread executor for concurrent API requests
        self._executor = ThreadPoolExecutor(max_workers=3)

        # Lock for thread-safe cache access
        self._cache_lock = threading.Lock()
        # Held while tags are read, changed and written back
        self._tags_lock = threading.Lock()

        # Index sync: one at a time, stopped by close()
        self._sync_lock = threading.Lock()
        self._stop_sync = threading.Event()

        # Create the ReadwiseReader client
        self._api = ReadwiseReader(token=token)

    def get_inbox(
        self, refresh: bool = False, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Get articles in the Inbox (new location in Readwise).

        Args:
            refresh: Force refresh even if cached data exists
            limit: Maximum number of items to return

        Returns:
            List of inbox articles in dict format
        """
        return self._get_category(
            cache_key="inbox", api_location="new", refresh=refresh, limit=limit
        )

    def get_inbox_with_retry(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Get inbox articles with retry polling to handle server-side caching.

        Args:
            limit: Maximum number of items to return

        Returns:
            List of inbox articles in dict format
        """
        return self._get_category_with_retry(
            cache_key="inbox", api_location="new", limit=limit
        )

    def get_feed(
        self, refresh: bool = False, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Get articles in the Feed.

        Args:
            refresh: Force refresh even if cached data exists
            limit: Maximum number of items to return

        Returns:
            List of feed articles in dict format
        """
        return self._get_category(
            cache_key="feed", api_location="feed", refresh=refresh, limit=limit
        )

    def get_feed_with_retry(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Get feed articles with retry polling to handle server-side caching.

        Args:
            limit: Maximum number of items to return

        Returns:
            List of feed articles in dict format
        """
        return self._get_category_with_retry(
            cache_key="feed", api_location="feed", limit=limit
        )

    def get_later(
        self, refresh: bool = False, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Get articles in Later.

        Args:
            refresh: Force refresh even if cached data exists
            limit: Maximum number of items to return

        Returns:
            List of later articles in dict format
        """
        return self._get_category(
            cache_key="later", api_location="later", refresh=refresh, limit=limit
        )

    def get_later_with_retry(self, limit: int | None = None) -> list[dict[str, Any]]:
        """Get later articles with retry polling to handle server-side caching.

        Args:
            limit: Maximum number of items to return

        Returns:
            List of later articles in dict format
        """
        return self._get_category_with_retry(
            cache_key="later", api_location="later", limit=limit
        )

    def get_shortlist(
        self, refresh: bool = False, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Get articles in the Shortlist.

        Args:
            refresh: Force refresh even if cached data exists
            limit: Maximum number of items to return

        Returns:
            List of shortlisted articles in dict format
        """
        return self._get_category(
            cache_key="shortlist",
            api_location="shortlist",
            refresh=refresh,
            limit=limit,
        )

    def get_shortlist_with_retry(
        self, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Get shortlist articles with retry polling to handle server-side caching.

        Args:
            limit: Maximum number of items to return

        Returns:
            List of shortlisted articles in dict format
        """
        return self._get_category_with_retry(
            cache_key="shortlist", api_location="shortlist", limit=limit
        )

    def _index_articles(self, articles: list[dict[str, Any]]) -> None:
        """Write fetched article metadata into the local index, if enabled."""
        if self.index is None or not articles:
            return
        try:
            self.index.upsert_many(articles)
        except Exception as e:  # noqa: BLE001 - index is best-effort, never break the API path
            logger.warning(f"Failed to update local index: {e}")

    def _index_set_location(self, article_id: str, location: str) -> None:
        """Record a move in the local index, if enabled."""
        if self.index is None:
            return
        try:
            self.index.set_location(article_id, location)
        except Exception as e:  # noqa: BLE001 - index is best-effort, never break the API path
            logger.warning(f"Failed to update location in local index: {e}")

    def _get_list(self, params: dict[str, Any]) -> dict[str, Any]:
        """Send one request to the document list endpoint.

        Args:
            params: Query parameters for ``/list/``.

        Returns:
            The decoded JSON response.

        Raises:
            ReadwiseRateLimitError: On 429, with ``retry_after`` from the header.
            ReadwiseAuthenticationError: On 401/403.
            ReadwiseServerError: On 5xx.
        """
        response: requests.Response = requests.get(
            url=f"{self._api.URL_BASE}/list/",
            headers={"Authorization": f"Token {self.token}"},
            params=params,
            timeout=self._timeout,
        )
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            header = response.headers.get("Retry-After", "")
            retry_after = int(header) if header.isdigit() else None
            self._prefetch_paused_until = time.monotonic() + max(
                _PREFETCH_PAUSE_SECONDS, float(retry_after or 0)
            )
            raise ReadwiseRateLimitError(retry_after=retry_after)
        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise ReadwiseAuthenticationError()
        if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            raise ReadwiseServerError(
                f"Server error listing documents: {status}", status_code=status
            )
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        return data

    def _fetch_list_page(self, params: dict[str, Any]) -> GetResponse:
        """Fetch and parse one page of the document list; see ``_get_list``."""
        return GetResponse(**self._get_list(params))

    @staticmethod
    def _new_sync_state(index: DocumentIndex, full: bool) -> dict[str, Any]:
        """Return the persisted state for a sync starting now."""
        updated_after = None if full else index.last_sync
        return {
            "cursor": None,
            "started": datetime.datetime.now(tz=datetime.UTC).isoformat(),
            "updated_after": updated_after.isoformat() if updated_after else None,
            "full": updated_after is None,
            "written": 0,
        }

    def sync_index(
        self,
        full: bool = False,
        progress: ProgressCallback | None = None,
        pacer: AdaptivePacer | None = None,
    ) -> int:
        """Refresh the local index from the API, paced below the rate limit.

        Fetches every document updated since the last sync (or everything when
        ``full`` is True or no sync has happened yet) one page at a time,
        writing each page into the index as it arrives. Requests are spaced by
        ``pacer``, which backs off whenever the API answers 429. The page
        cursor is stored in the index, so a sync interrupted by ``close()`` or
        an error resumes where it stopped. A completed full sync also removes
        documents that no longer exist remotely.

        Args:
            full: Ignore the last sync time and re-fetch everything.
            progress: Called after each page, while waiting and when done.
            pacer: Request pacing; defaults to a fresh :class:`AdaptivePacer`.

        Returns:
            Number of documents written so far in this sync (including pages
            written before a resume). Zero if no index is set or a sync is
            already running.
        """
        if self.index is None:
            return 0
        if not self._sync_lock.acquire(blocking=False):
            logger.info("Index sync already running")
            return 0
        try:
            return self._run_sync(
                self.index, full, progress or (lambda _: None), pacer or AdaptivePacer()
            )
        finally:
            self._sync_lock.release()

    def _fetch_page_paced(
        self,
        params: dict[str, Any],
        pacer: AdaptivePacer,
        report: ProgressCallback,
        written: int,
    ) -> GetResponse | None:
        """Fetch one list page, waiting out rate limits and transient failures.

        Returns:
            The page, or None if the sync was stopped while waiting.

        Raises:
            requests.RequestException: After too many consecutive failures.
            ReadwiseServerError: After too many consecutive failures.
        """
        failures = 0
        while not self._stop_sync.is_set():
            try:
                page = self._fetch_list_page(params)
            except ReadwiseRateLimitError as e:
                wait = pacer.on_rate_limit(e.retry_after)
                reason = "rate limited"
                logger.info(
                    f"Index sync rate limited; waiting {wait:.0f}s, "
                    f"then one request every {pacer.interval:.1f}s"
                )
            except (requests.RequestException, ReadwiseServerError) as e:
                failures += 1
                if failures > _SYNC_MAX_FAILURES:
                    logger.error(f"Index sync failed: {e}")
                    raise
                wait = pacer.on_rate_limit(None)
                reason = "request failed"
                logger.warning(f"Index sync request failed ({e}); retry in {wait:.0f}s")
            else:
                pacer.on_success()
                return page
            report(SyncProgress(written=written, waiting=wait, reason=reason))
            self._stop_sync.wait(wait)
        return None

    def _run_sync(
        self,
        index: DocumentIndex,
        full: bool,
        report: ProgressCallback,
        pacer: AdaptivePacer,
    ) -> int:
        """Page through the API into the index; see :meth:`sync_index`."""
        state = index.get_sync_state()
        if state is None or (full and not state.get("full")):
            state = self._new_sync_state(index, full)
            index.set_sync_state(state)
        else:
            logger.info(f"Resuming index sync after {state['written']} documents")

        written: int = state["written"]
        while True:
            params: dict[str, Any] = {}
            if state["updated_after"]:
                params["updatedAfter"] = state["updated_after"]
            if state["cursor"]:
                params["pageCursor"] = state["cursor"]
            page = self._fetch_page_paced(params, pacer, report, written)
            if page is None:
                logger.info(f"Index sync paused after {written} documents")
                return written

            articles = [self._convert_document_to_dict(doc) for doc in page.results]
            written += index.upsert_many(articles)
            state["cursor"] = page.next_page_cursor
            state["written"] = written
            if not state["cursor"]:
                break
            index.set_sync_state(state)
            report(SyncProgress(written=written))
            self._stop_sync.wait(pacer.interval)

        if state["full"]:
            removed = index.prune_indexed_before(state["started"])
            if removed:
                logger.info(f"Index sync removed {removed} stale documents")
        index.mark_synced(datetime.datetime.fromisoformat(state["started"]))
        index.clear_sync_state()
        logger.info(f"Index sync wrote {written} documents (full={state['full']})")
        report(SyncProgress(written=written, done=True))
        return written

    def get_archive(
        self, refresh: bool = False, limit: int | None = None, timeframe: str = "month"
    ) -> list[dict[str, Any]]:
        """Get articles in the Archive with date filtering.

        Args:
            refresh: Force refresh even if cached data exists
            limit: Maximum number of items to return
            timeframe: Time period to fetch (day, week, month, year)

        Returns:
            List of archived articles in dict format
        """
        cache: dict[str, Any] = self._category_cache["archive"]

        # CACHING DISABLED: Always fetch fresh data to prevent stale counts
        # current_time: float = time.time()
        # cache_age: float = current_time - cache["last_updated"]
        # if (
        #     not refresh
        #     and cache["data"]
        #     and cache_age < self._cache_expiry
        #     and cache.get("timeframe") == timeframe
        # ):
        #     data = cast(list[dict[str, Any]], cache["data"])
        #     return data[:limit] if limit else data

        current_time: float = time.time()
        try:
            # Calculate the date range based on timeframe
            updated_after: datetime.datetime = self._get_date_for_timeframe(
                timeframe=timeframe
            )

            # Get documents without withHtmlContent first to avoid potential issues
            try:
                documents: list[Document] = self._api.get_documents(
                    location="archive", updated_after=updated_after
                )

                # Convert to our internal format
                articles: list[dict[str, Any]] = [
                    self._convert_document_to_dict(document=doc) for doc in documents
                ]

                # Update the cache
                cache["data"] = articles
                cache["last_updated"] = current_time
                cache["complete"] = True
                cache["timeframe"] = timeframe

                # Update the article cache
                for article in articles:
                    self._article_cache[article["id"]] = article

                self._index_articles(articles)

                return articles[:limit] if limit else articles

            except _FETCH_ERRORS as e:
                logger.error(msg=f"Error in get_documents for archive: {e}")
                # Return whatever we have in the cache
                data = cast(list[dict[str, Any]], cache["data"])
                return data[:limit] if limit else data

        except Exception as e:  # noqa: BLE001 - last-resort fallback to cached data
            logger.error(msg=f"Error fetching archive: {e}")
            # Return whatever we have in the cache
            data = cast(list[dict[str, Any]], cache["data"])
            return data[:limit] if limit else data

    def _get_category_with_retry(
        self,
        cache_key: str,
        api_location: str,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Get articles with retry polling to handle server-side caching.

        This method fetches category data multiple times until the count stabilizes,
        which helps handle server-side caching issues where the API returns stale data
        immediately after a move/delete operation.

        Args:
            cache_key: Category key for cache (inbox, feed, later)
            api_location: Location value for readwise-api (new, feed, later)
            limit: Maximum number of items to return

        Returns:
            List of articles in dict format
        """
        logger.info(
            f"Fetching {cache_key} with retry polling (max {RETRY_MAX_ATTEMPTS} attempts)"
        )

        previous_count = None
        articles = []

        for attempt in range(1, RETRY_MAX_ATTEMPTS + 1):
            # Fetch from API
            articles = self._get_category(
                cache_key=cache_key,
                api_location=api_location,
                refresh=True,
                limit=limit,
            )
            current_count = len(articles)

            logger.info(
                f"Attempt {attempt}/{RETRY_MAX_ATTEMPTS}: Got {current_count} articles for {cache_key}"
            )

            # Check if count has stabilized (same as previous attempt)
            if previous_count is not None and current_count == previous_count:
                logger.info(
                    f"Count stabilized at {current_count} for {cache_key} after {attempt} attempts"
                )
                break

            previous_count = current_count

            # Wait before next retry (unless this is the last attempt)
            if attempt < RETRY_MAX_ATTEMPTS:
                logger.debug(f"Waiting {RETRY_DELAY_SECONDS}s before retry...")
                time.sleep(RETRY_DELAY_SECONDS)

        return articles

    def _get_date_for_timeframe(self, timeframe: str) -> datetime.datetime:
        """Get a date based on the specified timeframe.

        Args:
            timeframe: Time period to fetch (day, week, month, year)

        Returns:
            A datetime representing the start of the timeframe
        """
        now: datetime.datetime = datetime.datetime.now(datetime.UTC)

        if timeframe == "day":
            return now - datetime.timedelta(days=1)
        elif timeframe == "week":
            return now - datetime.timedelta(days=7)
        elif timeframe == "month":
            return now - datetime.timedelta(days=31)
        elif timeframe == "year":
            return now - datetime.timedelta(days=365)
        else:
            logger.warning(msg=f"Invalid timeframe: {timeframe}, using month")
            return now - datetime.timedelta(days=30)

    def _get_category(
        self,
        cache_key: str,
        api_location: str,
        refresh: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Get articles for a specific category with improved caching and performance.

        Args:
            cache_key: Category key for cache (inbox, feed, later)
            api_location: Location value for readwise-api (new, feed, later)
            refresh: Force refresh even if cached data exists
            limit: Maximum number of items to return

        Returns:
            List of articles in dict format
        """
        cache: dict[str, Any] = self._category_cache[cache_key]

        # CACHING DISABLED: Always fetch fresh data to prevent stale counts
        # Previous caching logic caused issues with counts not updating after moves
        # current_time: float = time.time()
        # cache_age: float = current_time - cache["last_updated"]
        # Only use cache if: not refreshing, has data, and not expired
        # if not refresh and cache["data"] and cache_age < self._cache_expiry:
        #     data = cast(list[dict[str, Any]], cache["data"])
        #     return data[:limit] if limit else data

        # Get fresh data from the API
        current_time: float = time.time()

        try:
            # Always reset the cache before fetching (caching disabled)
            cache["data"] = []
            cache["complete"] = False

            # Get documents without withHtmlContent first to avoid potential issues
            try:
                # Add a timeout to prevent hanging
                logger.debug(
                    f"Fetching {cache_key} from API (location={api_location}, refresh={refresh})"
                )
                documents: list[Document] = self._api.get_documents(
                    location=api_location
                )
                logger.debug(f"API returned {len(documents)} documents for {cache_key}")

                # Convert documents to our expected format - use a more efficient method
                # for large datasets
                articles: list[dict[str, Any]] = [
                    self._convert_document_to_dict(document=doc) for doc in documents
                ]

                # Update the cache
                with self._cache_lock:
                    cache["data"] = articles
                    cache["last_updated"] = current_time
                    cache["complete"] = True

                self._index_articles(articles)

                logger.debug(
                    f"Returning {len(articles)} articles for {cache_key} (limit={limit})"
                )
                return articles[:limit] if limit else articles

            except Exception as e:
                error_msg = str(e).lower()
                logger.error(msg=f"Error in get_documents for {cache_key}: {e}")

                # Check for specific error types that should raise exceptions
                if (
                    "401" in error_msg
                    or "unauthorized" in error_msg
                    or "authentication" in error_msg
                ):
                    raise ReadwiseAuthenticationError(
                        f"Authentication failed for {cache_key}: {e}"
                    ) from e
                elif "429" in error_msg or "rate limit" in error_msg:
                    raise ReadwiseRateLimitError(
                        f"Rate limit exceeded for {cache_key}: {e}"
                    ) from e
                elif (
                    "500" in error_msg
                    or "502" in error_msg
                    or "503" in error_msg
                    or "server error" in error_msg
                ):
                    raise ReadwiseServerError(
                        f"Readwise server error for {cache_key}: {e}"
                    ) from e
                else:
                    # For non-critical errors (404, network issues, etc.), return cached data (even if empty)
                    # This preserves backward compatibility
                    data = cast(list[dict[str, Any]], cache["data"])
                    return data[:limit] if limit else data

        except (
            ReadwiseAuthenticationError,
            ReadwiseRateLimitError,
            ReadwiseServerError,
        ):
            # Re-raise critical exceptions
            raise
        except Exception as e:  # noqa: BLE001 - last-resort fallback to cached data
            logger.error(msg=f"Unexpected error fetching {cache_key}: {e}")
            # Return cached data (even if empty) for unexpected errors
            # This maintains backward compatibility with the original behavior
            data = cast(list[dict[str, Any]], cache["data"])
            return data[:limit] if limit else data

    def _convert_document_to_dict(self, document: Any) -> dict[str, Any]:
        """Convert a Document object from readwise-api to a dictionary format.

        Args:
            document: The Document object from readwise-api

        Returns:
            Article data in dict format
        """
        try:
            location = document.location if isinstance(document.location, str) else ""
            # Convert document attributes to our dictionary format
            article_dict: dict[str, Any] = {
                "id": document.id,
                "title": document.title or "Untitled",
                "url": document.url or "",
                "author": document.author or "",
                "site_name": document.site_name or "",
                "word_count": document.word_count or 0,
                "created_at": document.created_at or "",
                "updated_at": document.updated_at or "",
                "published_date": document.published_date or "",
                "summary": document.summary or "",
                "content": document.content or "",  # Basic content
                "source_url": document.source_url or "",
                "first_opened_at": document.first_opened_at or "",
                "last_opened_at": document.last_opened_at or "",
                # Fields the API returns but the app previously dropped
                "location": location,
                "category": _str_attr(document, "category"),
                "tags": tag_names(getattr(document, "tags", None)),
                "notes": _str_attr(document, "notes"),
                "image_url": _str_attr(document, "image_url"),
                "saved_at": _str_attr(document, "saved_at"),
                "last_moved_at": _str_attr(document, "last_moved_at"),
                "parent_id": _str_attr(document, "parent_id"),
                "source": _str_attr(document, "source"),
                "archived": location == "archive",
                "saved_for_later": location == "later",
                # Add additional fields for compatibility with the existing code
                "read": document.reading_progress >= 95  # noqa: PLR2004
                if document.reading_progress
                else False,
                "state": "finished"
                if (document.reading_progress and document.reading_progress >= 95)  # noqa: PLR2004
                else "reading",
                "reading_progress": document.reading_progress or 0,
            }
            return article_dict
        except (AttributeError, TypeError, ValueError) as e:
            logger.error(msg=f"Error converting document to dict: {e}")
            # Try to create a minimal fallback dictionary
            try:
                return {
                    "id": getattr(document, "id", "unknown"),
                    "title": getattr(document, "title", "Error Loading Document"),
                    "url": getattr(document, "url", ""),
                    "archived": getattr(document, "location", "") == "archive",
                    "saved_for_later": getattr(document, "location", "") == "later",
                    "read": False,
                    "state": "reading",
                }
            except (AttributeError, TypeError, ValueError) as nested_e:
                logger.error(
                    f"Severe error in fallback dictionary creation: {nested_e}"
                )
                # Raise ArticleError if we can't even create a fallback
                raise ArticleError(
                    f"Failed to convert document to dictionary: {e}"
                ) from e

    def get_article(self, article_id: str) -> dict[str, Any] | None:
        """Get an article including its full content.

        Args:
            article_id: ID of the article to retrieve

        Returns:
            Article data in dict format or None if not found

        Raises:
            ValueError: If article_id is invalid
            ReadwiseAPIError: On authentication, rate limit, server or network
                errors
        """
        # Validate article_id - must be non-empty string with only safe characters
        if not article_id or not isinstance(article_id, str):
            raise ValueError("article_id must be a non-empty string")
        if not article_id.strip():
            raise ValueError("article_id cannot be empty or whitespace")
        if len(article_id) > _MAX_ARTICLE_ID_LENGTH:
            raise ValueError("article_id too long")
        # Only allow alphanumeric, hyphens, underscores
        if not all(c.isalnum() or c in "-_" for c in article_id):
            raise ValueError("article_id contains invalid characters")

        with self._cache_lock:
            cached = self._article_cache.get(article_id)
            if cached and (cached.get("content") or cached.get("html_content")):
                return cached
            pending = self._article_requests.get(article_id)
            if pending is None:
                request: Future[dict[str, Any] | None] = Future()
                self._article_requests[article_id] = request
        if pending is not None:
            return pending.result()

        try:
            article = self._fetch_article(article_id)
        except BaseException as e:
            with self._cache_lock:
                del self._article_requests[article_id]
            request.set_exception(e)
            raise
        with self._cache_lock:
            if article is not None:
                self._article_cache[article_id] = article
            del self._article_requests[article_id]
        request.set_result(article)
        return article

    def _fetch_article(self, article_id: str) -> dict[str, Any] | None:
        """Fetch an article's metadata and content in a single request."""
        try:
            data = self._get_list({"id": article_id, "withHtmlContent": "true"})
        except ReadwiseAPIError as e:
            logger.error(msg=f"API error fetching article {article_id}: {e}")
            raise
        except (requests.RequestException, ValueError) as e:
            logger.error(msg=f"Error fetching article {article_id}: {e}")
            raise ReadwiseAPIError(f"Could not fetch the article: {e}") from e

        results = data.get("results") or []
        if not results:
            logger.warning(msg=f"No article found with ID {article_id}")
            return None
        raw = results[0]
        # Not validated like Document, so an unexpected field can't block reading
        document = SimpleNamespace(**(dict.fromkeys(Document.model_fields) | raw))
        return self._convert_document_to_dict(document) | _article_content(raw)

    def prefetch_article(self, article_id: str) -> None:
        """Fetch an article into the cache ahead of time, if there is room for it.

        Does nothing while a sync is using the rate limit or for a while after
        the limit was hit. Errors are only logged: opening the article fetches
        it again and reports them.

        Args:
            article_id: ID of the article likely to be opened next
        """
        if self._sync_lock.locked() or time.monotonic() < self._prefetch_paused_until:
            logger.debug(f"Skipping prefetch of {article_id}")
            return
        try:
            self.get_article(article_id)
        except Exception as e:  # noqa: BLE001 - best effort, must not disturb reading
            logger.debug(f"Prefetch of {article_id} failed: {e}")

    def move_to_inbox(self, article_id: str) -> bool:
        """Move article to Inbox.

        Args:
            article_id: ID of the article to move

        Returns:
            True if successful, False otherwise
        """
        try:
            logger.info(f"Moving article {article_id} to inbox")
            success, response = readwise.update_document_location(
                document_id=article_id,
                location="new",  # 'new' is the v3 API name for inbox
            )

            if success:
                logger.info(f"Successfully moved article {article_id} to inbox")
                # Update cache
                with self._cache_lock:
                    if article_id in self._article_cache:
                        self._article_cache[article_id]["archived"] = False
                        self._article_cache[article_id]["saved_for_later"] = False
                        self._article_cache[article_id]["location"] = "new"

                self._index_set_location(article_id, "new")
                self._invalidate_cache()
                logger.debug("Cache invalidated after move to inbox")
                return True
            else:
                logger.error(
                    msg=f"Failed to move article {article_id} to inbox: {response}"
                )
                return False

        except _API_ERRORS as e:
            logger.error(msg=f"Error moving article {article_id} to inbox: {e}")
            return False

    def move_to_later(self, article_id: str) -> bool:
        """Move article to Later.

        Args:
            article_id: ID of the article to move

        Returns:
            True if successful, False otherwise
        """
        try:
            # Call the update_document_location function
            success, response = readwise.update_document_location(
                document_id=article_id, location="later"
            )

            if success:
                # Update cache
                with self._cache_lock:
                    if article_id in self._article_cache:
                        self._article_cache[article_id]["archived"] = False
                        self._article_cache[article_id]["saved_for_later"] = True
                        self._article_cache[article_id]["location"] = "later"

                self._index_set_location(article_id, "later")
                self._invalidate_cache()
                return True
            else:
                logger.error(
                    msg=f"Failed to move article {article_id} to later: {response}"
                )
                return False

        except _API_ERRORS as e:
            logger.error(msg=f"Error moving article {article_id} to later: {e}")
            return False

    def move_to_archive(self, article_id: str) -> bool:
        """Move article to Archive.

        Args:
            article_id: ID of the article to move

        Returns:
            True if successful, False otherwise
        """
        try:
            logger.info(f"Moving article {article_id} to archive")
            # Call the update_document_location function
            success, response = readwise.update_document_location(
                document_id=article_id, location="archive"
            )

            if success:
                logger.info(f"Successfully moved article {article_id} to archive")
                # Update cache
                with self._cache_lock:
                    if article_id in self._article_cache:
                        self._article_cache[article_id]["archived"] = True
                        self._article_cache[article_id]["saved_for_later"] = False
                        self._article_cache[article_id]["location"] = "archive"

                self._index_set_location(article_id, "archive")
                self._invalidate_cache()
                logger.debug("Cache invalidated after move to archive")
                return True
            else:
                logger.error(
                    msg=f"Failed to move article {article_id} to archive: {response}"
                )
                return False

        except _API_ERRORS as e:
            logger.error(msg=f"Error moving article {article_id} to archive: {e}")
            return False

    def move_to_shortlist(self, article_id: str) -> bool:
        """Move article to the Shortlist.

        The readwise-api package only accepts new/later/archive when updating a
        location, so this calls the v3 update endpoint directly.

        Args:
            article_id: ID of the article to move

        Returns:
            True if successful, False otherwise
        """
        try:
            logger.info(f"Moving article {article_id} to shortlist")
            http_response: requests.Response = requests.patch(
                url=f"{self._api.URL_BASE}/update/{article_id}/",
                headers={"Authorization": f"Token {self.token}"},
                json={"location": "shortlist"},
                timeout=self._timeout,
            )
            if http_response.status_code not in (HTTPStatus.OK, HTTPStatus.CREATED):
                logger.error(
                    msg=f"Failed to move article {article_id} to shortlist "
                    f"(status {http_response.status_code}): {http_response.text[:200]}"
                )
                return False

            with self._cache_lock:
                if article_id in self._article_cache:
                    self._article_cache[article_id]["archived"] = False
                    self._article_cache[article_id]["saved_for_later"] = False
                    self._article_cache[article_id]["location"] = "shortlist"

            self._index_set_location(article_id, "shortlist")
            self._invalidate_cache()
            return True

        except requests.RequestException as e:
            logger.error(msg=f"Error moving article {article_id} to shortlist: {e}")
            return False

    def move_articles(self, locations: dict[str, str]) -> tuple[set[str], str | None]:
        """Move several articles, each to its own location.

        Uses the bulk update endpoint. It doesn't document "shortlist" as a
        location, so those articles are updated one at a time.

        Args:
            locations: Article ID to API location (see ``LOCATIONS`` values).

        Returns:
            IDs of the articles that were moved, and a message if a request
            failed, in which case the remaining ones were not attempted.
            Articles rejected individually are only missing from the IDs.
        """
        bulk = [i for i in locations if locations[i] != LOCATIONS["shortlist"]]
        single = [i for i in locations if locations[i] == LOCATIONS["shortlist"]]
        batches = [
            bulk[start : start + _BULK_UPDATE_SIZE]
            for start in range(0, len(bulk), _BULK_UPDATE_SIZE)
        ] + [[article_id] for article_id in single]

        moved: set[str] = set()
        error: str | None = None
        for batch in batches:
            try:
                accepted = self._update_locations({i: locations[i] for i in batch})
            except ReadwiseAPIError as e:
                error = str(e)
            except (requests.RequestException, ValueError) as e:
                error = f"Request failed: {e}"
            if error is not None:
                logger.error(f"Error moving {len(batch)} articles: {error}")
                break
            for article_id in accepted:
                self._record_location(article_id, locations[article_id])
            moved |= accepted
        if moved:
            self._invalidate_cache()
        return moved, error

    def _update_locations(self, locations: dict[str, str]) -> set[str]:
        """Send one update request and return the IDs that were accepted."""
        ids = list(locations)
        if locations[ids[0]] == LOCATIONS["shortlist"]:
            path = f"update/{ids[0]}/"
            body: dict[str, Any] = {"location": locations[ids[0]]}
        else:
            return self._bulk_update([{"id": i, "location": locations[i]} for i in ids])
        response = self._patch(path, body)
        if response.status_code == HTTPStatus.NOT_FOUND:
            logger.warning(f"Article {ids[0]} not found when moving it")
            return set()
        response.raise_for_status()
        return set(ids)

    def _patch(self, path: str, body: dict[str, Any]) -> requests.Response:
        """Send one update request, raising for rate limit and login errors."""
        response: requests.Response = requests.patch(
            url=f"{self._api.URL_BASE}/{path}",
            headers={"Authorization": f"Token {self.token}"},
            json=body,
            timeout=self._timeout,
        )
        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise ReadwiseRateLimitError()
        if status in (HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN):
            raise ReadwiseAuthenticationError()
        return response

    def _bulk_update(self, updates: list[dict[str, Any]]) -> set[str]:
        """Send one bulk update and return the IDs that were accepted."""
        ids = {str(update["id"]) for update in updates}
        response = self._patch("bulk_update/", {"updates": updates})
        response.raise_for_status()
        # 207 means that some articles failed; each has its own result
        results = response.json().get("results") or []
        for result in results:
            if not result.get("success"):
                logger.warning(f"Could not update article: {result}")
        if response.status_code == HTTPStatus.OK and not results:
            return ids
        return {str(r.get("id")) for r in results if r.get("success")} & ids

    def edit_tags(
        self, article_ids: list[str], add: list[str], remove: list[str]
    ) -> tuple[dict[str, list[str]], str | None]:
        """Add and remove tags, keeping the other tags the articles have.

        An update replaces all tags of an article, so the current ones are
        fetched first (one request per article): the ones shown in the app may
        be outdated, and tags added elsewhere would be lost.

        Args:
            article_ids: IDs of the articles to change.
            add: Tags to add, unless present in any letter case.
            remove: Tags to remove.

        Returns:
            The new tags by article ID, and a message if a request failed, in
            which case articles that are missing were not changed.
        """
        edited: dict[str, list[str]] = {}
        error: str | None = None
        with self._tags_lock:
            for start in range(0, len(article_ids), _BULK_UPDATE_SIZE):
                wanted: dict[str, list[str]] = {}
                changed: list[str] = []
                try:
                    for article_id in article_ids[start : start + _BULK_UPDATE_SIZE]:
                        current = self._current_tags(article_id)
                        if current is None:
                            continue
                        tags = [tag for tag in current if tag not in remove]
                        present = {tag.casefold() for tag in tags}
                        tags += [tag for tag in add if tag.casefold() not in present]
                        wanted[article_id] = sorted(tags)
                        if set(tags) != set(current):
                            changed.append(article_id)
                except (ReadwiseAPIError, requests.RequestException, ValueError) as e:
                    # Still save the articles before this one
                    error = str(e)
                try:
                    accepted = (
                        self._bulk_update(
                            [{"id": i, "tags": wanted[i]} for i in changed]
                        )
                        if changed
                        else set()
                    )
                except (ReadwiseAPIError, requests.RequestException, ValueError) as e:
                    error = str(e)
                    accepted = set()
                for article_id, tags in wanted.items():
                    if article_id in accepted or article_id not in changed:
                        edited[article_id] = tags
                        self._record_tags(article_id, tags)
                if error is not None:
                    logger.error(f"Error editing tags: {error}")
                    break
        if edited:
            self._invalidate_cache()
        return edited, error

    def _current_tags(self, article_id: str) -> list[str] | None:
        """Fetch the tags an article has now, or None if it can't be found."""
        results = self._get_list({"id": article_id}).get("results") or []
        if not results or "tags" not in results[0]:
            logger.warning(f"Could not get the tags of article {article_id}")
            return None
        return tag_names(results[0]["tags"])

    def _record_tags(self, article_id: str, tags: list[str]) -> None:
        """Update the article cache and local index after a tag change."""
        with self._cache_lock:
            cached = self._article_cache.get(article_id)
            if cached is not None:
                cached["tags"] = tags
        if self.index is not None:
            try:
                self.index.set_tags(article_id, tags)
            except Exception as e:  # noqa: BLE001 - index is best-effort, never break the API path
                logger.warning(f"Failed to update tags in index: {e}")

    def _record_location(self, article_id: str, location: str) -> None:
        """Update the article cache and local index after a move."""
        with self._cache_lock:
            cached = self._article_cache.get(article_id)
            if cached is not None:
                cached["archived"] = location == LOCATIONS["archive"]
                cached["saved_for_later"] = location == LOCATIONS["later"]
                cached["location"] = location
        self._index_set_location(article_id, location)

    def mark_seen(self, article_id: str, seen: bool = True) -> bool:
        """Mark an article as seen (opened) or unseen in Readwise.

        Seen sets ``first_opened_at`` / ``last_opened_at``; unseen clears them.

        Args:
            article_id: ID of the article to update
            seen: True to mark as seen, False to mark as unseen

        Returns:
            True if successful, False otherwise
        """
        try:
            success, response = readwise.update_document_seen(
                document_id=article_id, seen=seen
            )
        except _API_ERRORS as e:
            logger.error(msg=f"Error marking article {article_id} seen={seen}: {e}")
            return False
        if not success:
            logger.error(
                msg=f"Failed to mark article {article_id} seen={seen}: {response}"
            )
            return False

        now = datetime.datetime.now(tz=datetime.UTC).isoformat()
        with self._cache_lock:
            cached = self._article_cache.get(article_id)
            if cached is not None:
                if seen:
                    cached["first_opened_at"] = cached.get("first_opened_at") or now
                    cached["last_opened_at"] = now
                else:
                    cached["first_opened_at"] = ""
                    cached["last_opened_at"] = ""
        if self.index is not None:
            try:
                self.index.set_seen(article_id, seen)
            except Exception as e:  # noqa: BLE001 - index is best-effort, never break the API path
                logger.warning(f"Failed to update seen state in index: {e}")
        self._invalidate_cache()
        return True

    def delete_article(self, article_id: str) -> bool:
        """Delete an article from Readwise.

        Args:
            article_id: ID of the article to delete

        Returns:
            True if successful, False otherwise
        """
        try:
            # Call the delete_document function
            readwise.delete_document(document_id=article_id)

            if self.index is not None:
                try:
                    self.index.delete(article_id)
                except Exception as e:  # noqa: BLE001 - index is best-effort, never break the API path
                    logger.warning(f"Failed to remove {article_id} from index: {e}")
            return True

        except _API_ERRORS as e:
            logger.error(msg=f"Error deleting article {article_id}: {e}")
            return False

    def get_more_articles(self, category: str) -> list[dict[str, Any]]:
        """Get the next page of articles for a category.

        Args:
            category: Category to fetch more articles for

        Returns:
            List of newly loaded articles
        """
        # For archive, we can try using a longer timeframe
        if category == "archive":
            current_timeframe = self._category_cache["archive"].get(
                "timeframe", "month"
            )

            # Try to expand the timeframe
            if current_timeframe == "day":
                new_timeframe = "week"
            elif current_timeframe == "week":
                new_timeframe = "month"
            elif current_timeframe == "month":
                new_timeframe = "year"
            else:
                new_timeframe = current_timeframe  # Keep current timeframe

            # Reload with new timeframe if different
            if new_timeframe != current_timeframe:
                return self.get_archive(refresh=True, timeframe=new_timeframe)
            else:
                # If already using longest timeframe, just refresh
                return self.get_archive(refresh=True)

        # For other categories, just force a refresh
        self._invalidate_cache_for_category(category)

        fetchers = {
            "inbox": self.get_inbox,
            "feed": self.get_feed,
            "later": self.get_later,
            "shortlist": self.get_shortlist,
        }
        fetcher = fetchers.get(category)
        if fetcher is None:
            logger.error(msg=f"Unknown category: {category}")
            return []
        return fetcher(refresh=True)

    def _invalidate_cache_for_category(self, category: str) -> None:
        """Invalidate cache for a specific category.

        Args:
            category: Category to invalidate
        """
        with self._cache_lock:
            if category in self._category_cache:
                # Preserve the timeframe for archive
                timeframe = (
                    self._category_cache[category].get("timeframe", "month")
                    if category == "archive"
                    else None
                )

                self._category_cache[category] = {
                    "data": [],
                    "last_updated": 0,
                    "complete": False,
                }

                # Restore timeframe for archive
                if category == "archive" and timeframe:
                    self._category_cache[category]["timeframe"] = timeframe

    def _invalidate_cache(self) -> None:
        """Invalidate all caches."""
        for category in self._category_cache:
            self._invalidate_cache_for_category(category=category)

    def clear_cache(self) -> None:
        """Clear the entire cache."""
        self._invalidate_cache()
        self._article_cache = {}

    def get_feed_count(self) -> int:
        """Get count of unread articles in the Feed efficiently.

        Returns:
            Number of unread feed articles
        """
        try:
            # Try to get from cache first
            feed_cache = self._category_cache.get("feed", {})
            feed_data = feed_cache.get("data", [])

            if feed_data:
                # Count unread articles (first_opened_at is empty)
                return len([a for a in feed_data if a.get("first_opened_at") == ""])

            # If no cache, make a lightweight API call
            documents: list[Document] = self._api.get_documents(location="feed")
            unread_count = len([doc for doc in documents if not doc.first_opened_at])

            return unread_count
        except _API_ERRORS as e:
            logger.error(f"Error getting feed count: {e}")
            return 0

    def get_later_count(self) -> int:
        """Get count of articles in Later efficiently.

        Returns:
            Number of articles in Later
        """
        try:
            # Try to get from cache first
            later_cache = self._category_cache.get("later", {})
            later_data = later_cache.get("data", [])

            if later_data:
                return len(later_data)

            # If no cache, make a lightweight API call
            documents: list[Document] = self._api.get_documents(location="later")
            return len(documents)
        except _API_ERRORS as e:
            logger.error(f"Error getting later count: {e}")
            return 0

    def save_document(  # noqa: PLR0912, PLR0913, PLR0917
        self,
        url: str,
        html: str | None = None,
        title: str | None = None,
        author: str | None = None,
        summary: str | None = None,
        published_date: str | None = None,
        image_url: str | None = None,
        location: str | None = None,
        category: str | None = None,
        saved_using: str | None = None,
        tags: list[str] | None = None,
        notes: str | None = None,
        should_clean_html: bool = False,
    ) -> tuple[bool, Any]:
        """Save a document to Readwise Reader.

        Args:
            url: Document URL (required). Can include query parameters.
            html: Custom HTML content to save. If provided, Readwise uses this
                  instead of scraping the URL. Optional.
            title: Override document title. Optional.
            author: Override document author. Optional.
            summary: Document summary/description. Optional.
            published_date: ISO 8601 formatted publication date. Optional.
            image_url: Cover/thumbnail image URL. Optional.
            location: Initial location in Readwise. One of: "new", "later",
                      "archive", "feed". Optional, defaults to "new".
            category: Document type. One of: "article", "email", "rss",
                      "highlight", "note", "pdf", "epub", "tweet", "video".
                      Optional.
            saved_using: String identifying the source/tool that saved this.
                         Example: "rwreader-html-redownload". Optional.
            tags: List of tag strings to apply. Optional.
            notes: Top-level document note. Optional.
            should_clean_html: Whether Readwise should auto-clean the provided HTML.
                              Only used if html is provided. Defaults to False.

        Returns:
            Tuple of (success: bool, response: PostResponse)
        """
        try:
            logger.debug(msg="Saving document to Readwise using direct HTTP request")
            # Build the payload manually to avoid validation issues
            payload_dict: dict[str, Any] = {"url": url}

            if html is not None:
                payload_dict["html"] = html
                payload_dict["should_clean_html"] = should_clean_html
            if title is not None:
                payload_dict["title"] = title
            if author is not None:
                payload_dict["author"] = author
            if summary is not None:
                payload_dict["summary"] = summary
            if published_date is not None:
                payload_dict["published_date"] = published_date
            if image_url is not None:
                payload_dict["image_url"] = image_url
            if location is not None:
                payload_dict["location"] = location
            if category is not None:
                payload_dict["category"] = category
            if saved_using is not None:
                payload_dict["saved_using"] = saved_using
            if tags is not None:
                payload_dict["tags"] = tags
            if notes is not None:
                payload_dict["notes"] = notes

            # Make the direct HTTP request to avoid the readwise-api validation issues
            http_response: requests.Response = requests.post(
                url=f"{self._api.URL_BASE}/save/",
                headers={"Authorization": f"Token {self.token}"},
                json=payload_dict,
                timeout=self._timeout,
            )

            logger.debug(
                msg=f"Readwise API response status: {http_response.status_code}"
            )

            # Check response status - both 200 (OK) and 201 (Created) are success
            if http_response.status_code in (HTTPStatus.OK, HTTPStatus.CREATED):
                response_data = http_response.json()
                # Create a simple object with id and url attributes
                response = SimpleNamespace(
                    id=response_data.get("id"), url=response_data.get("url")
                )
                logger.info(msg=f"Successfully saved document with ID: {response.id}")
                self._invalidate_cache()
                return True, response
            else:
                try:
                    error_data = http_response.json()
                    logger.error(
                        msg=f"Error saving document to Readwise (status {http_response.status_code}): {error_data}"
                    )
                except ValueError:
                    logger.error(
                        msg=f"Error saving document to Readwise (status {http_response.status_code}): {http_response.text}"
                    )

                return False, None

        except (requests.RequestException, ValueError):
            logger.exception(msg="Error saving document to Readwise")
            # Return a tuple with success=False and None for response
            return False, None

    def close(self) -> None:
        """Close the client and clean up resources."""
        # Stop a background index sync; its cursor is saved for the next run
        self._stop_sync.set()
        try:
            self._executor.shutdown(wait=False)
        except RuntimeError as e:
            logger.error(msg=f"Error shutting down executor: {e}")
        if self.index is not None:
            self.index.close()
