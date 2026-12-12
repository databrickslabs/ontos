import hashlib
import os
import signal
import time
from functools import cached_property, wraps
from typing import Any, Callable, Dict, NoReturn, Optional

from databricks import sql
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import (
    DatabricksError,
    DeadlineExceeded,
    InternalError,
    RequestLimitExceeded,
    ResourceExhausted,
    TemporarilyUnavailable,
    TooManyRequests,
)
from fastapi import Depends, Header, Request
from typing import Optional as OptionalType

from .api_errors import UserTokenRequiredError
from .config import Settings, get_settings
from src import __version__

# Configure logging
from src.common.logging import get_logger
logger = get_logger(__name__)

# Module-level cache for workspace clients (persists across requests)
# Key: user identifier (email or token hash), Value: (CachingWorkspaceClient, token_hash, last_access_time)
_CLIENT_CACHE: Dict[str, tuple[Any, str, float]] = {}
_CACHE_CLEANUP_INTERVAL = 300  # Clean up every 5 minutes
_CACHE_MAX_AGE = 600  # Keep clients for max 10 minutes of inactivity
_LAST_CLEANUP_TIME = time.time()

def _cleanup_client_cache():
    """Remove stale client instances from cache."""
    global _LAST_CLEANUP_TIME
    current_time = time.time()

    # Only cleanup if interval has passed
    if current_time - _LAST_CLEANUP_TIME < _CACHE_CLEANUP_INTERVAL:
        return

    _LAST_CLEANUP_TIME = current_time
    # Snapshot + pop: sync routes/dependencies call this from FastAPI's threadpool, so another
    # thread may add or remove entries meanwhile
    stale_keys = [
        key for key, (_, _, last_access) in list(_CLIENT_CACHE.items())
        if current_time - last_access > _CACHE_MAX_AGE
    ]

    for key in stale_keys:
        _CLIENT_CACHE.pop(key, None)
        logger.info(f"Cleaned up stale workspace client for user: {key}")

def _get_token_hash(token: str) -> str:
    """Generate a hash of the token for cache comparison."""
    return hashlib.sha256(token.encode()).hexdigest()[:16]

class TimeoutError(Exception):
    """Exception raised when a function times out."""

# SDK failures worth riding out with the last good result, for at most _STALE_MAX_AGE seconds
_TRANSIENT_SDK_ERRORS = (
    DeadlineExceeded,
    InternalError,
    RequestLimitExceeded,
    ResourceExhausted,
    TemporarilyUnavailable,
    TooManyRequests,
)
_STALE_MAX_AGE = 300
_MISSING = object()


def _is_transient(error: Exception) -> bool:
    """Whether a failed listing may fall back to stale cached data.

    Anything else (permission revoked, auth failure, bad request) must surface instead of
    serving a listing the user may no longer be allowed to see. ``DatabricksError`` derives
    from ``OSError``, so SDK errors are classified before the network-error check.
    """
    if isinstance(error, DatabricksError):
        # A bare DatabricksError is a response the SDK could not map (e.g. a gateway 502 or a
        # non-JSON proxy page); every mapped 4xx is a subclass and stays non-transient
        return type(error) is DatabricksError or isinstance(error, _TRANSIENT_SDK_ERRORS)
    # Network failures (requests' exceptions and the builtin TimeoutError are OSErrors) and
    # this module's TimeoutError
    return isinstance(error, (OSError, TimeoutError))


class CachingWorkspaceClient(WorkspaceClient):
    def __init__(self, client: WorkspaceClient, timeout: int = 30):
        self._client = client
        self._cache: Dict[str, Any] = {}
        self._cache_times: Dict[str, float] = {}
        self._cache_duration = 60  # 1 minute in seconds
        self._timeout = timeout

    def __call__(self, timeout: int = 30):
        return CachingWorkspaceClient(self._client, timeout=timeout)

    def clear_cache(self, key: Optional[str] = None):
        """Clear the cache. If key is provided, clear only that key."""
        if key:
            self._cache.pop(key, None)
            self._cache_times.pop(key, None)
            logger.info(f"Cleared cache for {key}")
        else:
            self._cache.clear()
            self._cache_times.clear()
            logger.info("Cleared all cache")

    def _make_api_call(self, func: Callable, *args, **kwargs) -> Any:
        """Execute a function with a timeout.
        
        Args:
            func: The function to execute
            *args: Positional arguments to pass to the function
            **kwargs: Keyword arguments to pass to the function
            
        Returns:
            The result of the function call
            
        Raises:
            TimeoutError: If the function call times out
        """
        try:
            # Directly call the function without signal-based timeout
            # Rely on underlying SDK/HTTP client timeouts configured elsewhere
            # or add asyncio timeout if func is async and called in event loop
            result = func(*args, **kwargs)
            return result
        except Exception as e:
             # Log the original exception if needed
             logger.error(f"Error during API call in _make_api_call: {e}")
             raise # Re-raise the original exception

    def _cache_result(self, key: str) -> Callable:
        def decorator(func: Callable) -> Callable:
            @wraps(func)
            def wrapper(*args, **kwargs):
                current_time = time.time()
                # Single .get() reads: other threadpool threads may evict the entry meanwhile
                cached = self._cache.get(key, _MISSING)
                age = current_time - self._cache_times.get(key, float('-inf'))
                # Check if we have a cached result that's still valid
                if cached is not _MISSING and age < self._cache_duration:
                    logger.info(f"Cache hit for {key} (age: {age:.1f}s)")
                    return cached

                # Call the actual function and cache the result
                logger.info(f"Cache miss for {key}, calling Databricks workspace")
                try:
                    result = self._make_api_call(func, *args, **kwargs)
                    self._cache[key] = result
                    self._cache_times[key] = current_time
                    return result
                except Exception as e:
                    logger.error(f"Error fetching {key}: {e}")
                    if _is_transient(e) and cached is not _MISSING and age < _STALE_MAX_AGE:
                        logger.warning(f"Returning stale cached data for {key} (age: {age:.1f}s)")
                        return cached
                    # Not transient, or too old to stand in: the next call must try again
                    self._cache.pop(key, None)
                    self._cache_times.pop(key, None)
                    raise
            return wrapper
        return decorator

    @property
    def clusters(self):
        class CachedClusters:
            def __init__(self, parent):
                self._parent = parent

            def list(self):
                return self._parent._cache_result('clusters.list')(
                    lambda: list(self._parent._client.clusters.list())
                )()

        return CachedClusters(self)

    @property
    def connections(self):
        class CachedConnections:
            def __init__(self, parent):
                self._parent = parent

            def list(self):
                return self._parent._cache_result('connections.list')(
                    lambda: list(self._parent._client.connections.list())
                )()

            def get(self, name: str = None, **kwargs):
                return self._parent._client.connections.get(name=name, **kwargs)

        return CachedConnections(self)

    @property
    def catalogs(self):
        class CachedCatalogs:
            def __init__(self, parent):
                self._parent = parent

            def list(self):
                return self._parent._cache_result('catalogs.list')(
                    lambda: list(self._parent._client.catalogs.list())
                )()

            def get(self, name: str):
                """Get a catalog by name - cached."""
                cache_key = f'catalogs.get::{name}'
                return self._parent._cache_result(cache_key)(
                    lambda: self._parent._client.catalogs.get(name)
                )()

            def create(self, name: str, **kwargs):
                """Create a catalog - delegates to client and clears list cache."""
                result = self._parent._client.catalogs.create(name=name, **kwargs)
                # Invalidate the list cache since we added a new catalog
                self._parent.clear_cache('catalogs.list')
                return result

        return CachedCatalogs(self)

    @property
    def schemas(self):
        class CachedSchemas:
            def __init__(self, parent):
                self._parent = parent

            # Schemas are listed per catalog
            def list(self, catalog_name: str):
                cache_key = f'schemas.list::{catalog_name}' 
                return self._parent._cache_result(cache_key)(
                    # Convert generator to list for caching
                    lambda: list(self._parent._client.schemas.list(catalog_name=catalog_name))
                )()

            def get(self, full_name: str):
                """Get a schema by full name (catalog.schema) - cached."""
                cache_key = f'schemas.get::{full_name}'
                return self._parent._cache_result(cache_key)(
                    lambda: self._parent._client.schemas.get(full_name=full_name)
                )()

        return CachedSchemas(self)

    @property
    def tables(self):
        class CachedTables:
            def __init__(self, parent):
                self._parent = parent

            # Tables are listed per catalog and schema
            def list(self, catalog_name: str, schema_name: str):
                cache_key = f'tables.list::{catalog_name}::{schema_name}'
                return self._parent._cache_result(cache_key)(
                    # Convert generator to list for caching
                    lambda: list(self._parent._client.tables.list(catalog_name=catalog_name, schema_name=schema_name))
                )()
            
            # Get a single table by full name - delegate to underlying client
            def get(self, full_name: str = None, **kwargs):
                # Use cache for individual table lookups too
                if full_name:
                    cache_key = f'tables.get::{full_name}'
                    return self._parent._cache_result(cache_key)(
                        lambda: self._parent._client.tables.get(full_name=full_name, **kwargs)
                    )()
                return self._parent._client.tables.get(**kwargs)

        return CachedTables(self)

    # Delegate all other attributes to the original client
    def __getattr__(self, name):
        # Ensure we don't accidentally delegate properties we've explicitly handled
        if name in ['clusters', 'connections', 'catalogs', 'schemas', 'tables']:
            # This case shouldn't typically be hit due to @property lookups,
            # but added as a safeguard.
             raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}' - use the property")
        return getattr(self._client, name)

def _verify_workspace_client(ws: WorkspaceClient, skip_cluster_check: bool = False) -> WorkspaceClient:
    """
    Verify the Databricks WorkspaceClient configuration and connectivity.
    
    Args:
        ws: WorkspaceClient to verify
        skip_cluster_check: If True, skip cluster API verification (useful for OBO tokens with limited scopes)
    """
    # Verify Databricks workspace is accessible
    if skip_cluster_check:
        # For OBO tokens with limited scopes, use a lighter verification
        try:
            ws.current_user.me()
            logger.info("Workspace connectivity verified successfully (OBO mode)")
        except Exception as e:
            logger.error(f"Failed to verify workspace connectivity: {e}")
            raise
    else:
        # For service principal tokens, use cluster API which works on all workspace types
        try:
            ws.clusters.select_spark_version()
            logger.info("Workspace connectivity verified successfully")
        except Exception as e:
            # Some workspaces (e.g. gov/restricted) deny clusters API to app SPs even
            # when basic auth is fine. Fall back to current_user.me() before giving up.
            logger.warning(f"Cluster API check failed ({e}); falling back to current_user.me()")
            try:
                ws.current_user.me()
                logger.info("Workspace connectivity verified successfully (fallback mode)")
            except Exception as fallback_e:
                logger.error(f"Failed to verify workspace connectivity: {fallback_e}")
                raise

    return ws

def get_workspace_client(settings: Optional[Settings] = None, timeout: int = 30) -> WorkspaceClient:
    """Get a configured Databricks workspace client with caching.

    Supports both explicit token authentication (for local development) and implicit
    authentication (for Databricks Apps where credentials are provided by the platform).

    Args:
        settings: Application settings (optional, will be fetched if not provided)
        timeout: Timeout in seconds for API calls

    Returns:
        Cached workspace client instance with verified connectivity and telemetry
    """
    # CI/E2E testing mode: return a mock client to avoid real Databricks connections
    if os.getenv('MOCK_WORKSPACE_CLIENT', '').lower() == 'true':
        if 'mock_ws' in _CLIENT_CACHE:
            return _CLIENT_CACHE['mock_ws'][0]
        from unittest.mock import MagicMock
        mock = MagicMock(spec=WorkspaceClient)
        mock.current_user.me.return_value = MagicMock(user_name="ci-test@example.com", display_name="CI Test User")
        directory_file = os.getenv('MOCK_WORKSPACE_DIRECTORY', '').strip()
        if directory_file:
            # Users and groups for the mock client (see mock_directory)
            from src.common.mock_directory import MockDirectory
            MockDirectory.from_file(directory_file).install(mock)
            logger.info("Mock workspace client users and groups from %s", directory_file)
        logger.info("Using MOCK workspace client (MOCK_WORKSPACE_CLIENT=true)")
        _CLIENT_CACHE['mock_ws'] = (mock, 'mock', time.time())
        return mock

    if settings is None:
        settings = get_settings()

    # Cleanup stale clients periodically
    _cleanup_client_cache()

    # Determine authentication mode and cache key
    token = settings.DATABRICKS_TOKEN
    profile = settings.DATABRICKS_CONFIG_PROFILE
    skip_cluster_check = False

    if token:
        # Explicit token authentication (e.g., local development)
        token_hash = _get_token_hash(token)
        cache_key = f"sp_{token_hash}"  # sp = service principal
        
        # Check if we have a cached client with matching token
        if cache_key in _CLIENT_CACHE:
            cached_client, cached_token_hash, _ = _CLIENT_CACHE[cache_key]
            if cached_token_hash == token_hash:
                # Update last access time
                _CLIENT_CACHE[cache_key] = (cached_client, token_hash, time.time())
                logger.info(f"Reusing cached service principal workspace client")
                return cached_client
        
        # Log environment values with obfuscated token
        masked_token = f"{token[:4]}...{token[-4:]}"
        logger.info(f"Initializing NEW service principal workspace client with host: {settings.DATABRICKS_HOST}, token: {masked_token}, timeout: {timeout}s")
        
        # Create client with explicit token
        # Explicitly set auth_type to 'pat' to prevent SDK from using OAuth env vars
        client = WorkspaceClient(
            host=settings.DATABRICKS_HOST,
            token=token,
            auth_type="pat",  # Force PAT authentication, ignore OAuth env vars
            product="ontos",
            product_version=__version__
        )
        
        cache_identifier = token_hash
    elif profile:
        # CLI profile authentication (OAuth U2M from ~/.databrickscfg, auto-refreshes)
        cache_key = f"profile_{profile}"

        if cache_key in _CLIENT_CACHE:
            cached_client, cached_identifier, _ = _CLIENT_CACHE[cache_key]
            _CLIENT_CACHE[cache_key] = (cached_client, cached_identifier, time.time())
            logger.info(f"Reusing cached profile workspace client (profile={profile})")
            return cached_client

        logger.info(f"Initializing NEW profile workspace client (profile={profile}, timeout={timeout}s)")

        # Don't pass host explicitly: profile carries it; passing both can make the SDK
        # ignore the profile's auth and fall back to env-based auth.
        client = WorkspaceClient(
            profile=profile,
            product="ontos",
            product_version=__version__,
        )

        cache_identifier = profile
        # U2M tokens commonly lack clusters:read; use lighter verification
        skip_cluster_check = True
    else:
        # Implicit authentication (e.g., Databricks Apps)
        cache_key = "implicit_auth"
        
        # Check if we have a cached implicit auth client
        if cache_key in _CLIENT_CACHE:
            cached_client, cached_identifier, _ = _CLIENT_CACHE[cache_key]
            # Update last access time
            _CLIENT_CACHE[cache_key] = (cached_client, cached_identifier, time.time())
            logger.info(f"Reusing cached implicit auth workspace client")
            return cached_client
        
        logger.info(f"Initializing NEW implicit auth workspace client with host: {settings.DATABRICKS_HOST}, timeout: {timeout}s")
        
        # Create client with implicit authentication (no token parameter)
        client = WorkspaceClient(
            host=settings.DATABRICKS_HOST,
            product="ontos",
            product_version=__version__
        )
        
        cache_identifier = "implicit"

    # Verify connectivity and set telemetry headers
    verified_client = _verify_workspace_client(client, skip_cluster_check=skip_cluster_check)

    caching_client = CachingWorkspaceClient(verified_client, timeout=timeout)

    # Store in cache
    _CLIENT_CACHE[cache_key] = (caching_client, cache_identifier, time.time())

    return caching_client

# Directory (SCIM users/groups) lookups made while a request or a workflow step waits
DIRECTORY_LOOKUP_HTTP_TIMEOUT_SECONDS = 5
DIRECTORY_LOOKUP_RETRY_TIMEOUT_SECONDS = 5
_DIRECTORY_CLIENT_KEY = 'directory_lookup'


def get_directory_lookup_client(settings: Optional[Settings] = None) -> WorkspaceClient:
    """The app's own client for directory lookups, with short timeouts.

    The SDK's defaults retry a failing call for 300 s (``retry_timeout_seconds``),
    and ``get_workspace_client`` checks connectivity first with the same budget. A
    lookup made while recipients resolve or a request waits would then hold its
    caller (and its DB session) for minutes when the workspace can't be reached.
    This client gives up after ``DIRECTORY_LOOKUP_RETRY_TIMEOUT_SECONDS`` (each
    attempt after ``DIRECTORY_LOOKUP_HTTP_TIMEOUT_SECONDS``) and skips the
    connectivity check. It authenticates as the app, like ``get_workspace_client``,
    and is cached the same way.
    """
    if os.getenv('MOCK_WORKSPACE_CLIENT', '').lower() == 'true':
        return get_workspace_client(settings)

    if settings is None:
        settings = get_settings()
    _cleanup_client_cache()

    token = settings.DATABRICKS_TOKEN
    profile = settings.DATABRICKS_CONFIG_PROFILE
    if token:
        identifier = f"sp_{_get_token_hash(token)}"
        auth: Dict[str, Any] = {'host': settings.DATABRICKS_HOST, 'token': token, 'auth_type': 'pat'}
    elif profile:
        identifier = f"profile_{profile}"
        auth = {'profile': profile}
    else:
        # The platform's credentials; a change of host needs a new client
        identifier = f"implicit_{settings.DATABRICKS_HOST or ''}"
        auth = {'host': settings.DATABRICKS_HOST}

    cached = _CLIENT_CACHE.get(_DIRECTORY_CLIENT_KEY)
    if cached and cached[1] == identifier:
        _CLIENT_CACHE[_DIRECTORY_CLIENT_KEY] = (cached[0], identifier, time.time())
        return cached[0]

    from databricks.sdk.config import Config

    config = Config(
        **auth,
        http_timeout_seconds=DIRECTORY_LOOKUP_HTTP_TIMEOUT_SECONDS,
        retry_timeout_seconds=DIRECTORY_LOOKUP_RETRY_TIMEOUT_SECONDS,
        product="ontos",
        product_version=__version__,
    )
    client = WorkspaceClient(config=config)
    _CLIENT_CACHE[_DIRECTORY_CLIENT_KEY] = (client, identifier, time.time())
    return client


USER_TOKEN_REQUIRED_MESSAGE = "This request needs the user's Databricks token, and it has none."


def sp_fallback_allowed(settings: Settings) -> bool:
    """Whether a request without the user's token may use the app's own client.

    Refused by default. Two explicit opt-ins keep the fallback:
    - ENV=LOCAL* (the documented local setting): no Databricks Apps proxy forwards
      a user token there.
    - OBO_ALLOW_SP_FALLBACK=true: a deployment without on-behalf-of auth enabled.
    Neither is set in app.yaml (ENV=PROD there, and PROD is the default).
    """
    if str(getattr(settings, 'ENV', '') or '').upper().startswith('LOCAL'):
        return True
    return getattr(settings, 'OBO_ALLOW_SP_FALLBACK', False) is True


def warn_if_sp_fallback(settings: Settings) -> bool:
    """Log at startup when requests without a user token may read as the app.

    With the fallback, a request with no forwarded token gets the app's client:
    a user-started compliance run, and the other reads made on behalf of the
    user, then see what the app's service principal sees, not what the user does.
    """
    if not sp_fallback_allowed(settings):
        return False
    logger.warning(
        "On-behalf-of fallback is on (ENV=%s, OBO_ALLOW_SP_FALLBACK=%s): requests without "
        "a user token read Databricks as the app's service principal, including "
        "user-started compliance runs. Unset both outside local development.",
        getattr(settings, 'ENV', None), getattr(settings, 'OBO_ALLOW_SP_FALLBACK', None),
    )
    return True


def raise_user_token_required() -> NoReturn:
    """Refuse a request that needs the user's token and has none (403, coded)."""
    from fastapi import HTTPException

    logger.warning("OBO token not found in request headers; on-behalf-of client refused")
    error = UserTokenRequiredError(USER_TOKEN_REQUIRED_MESSAGE)
    raise HTTPException(status_code=403, detail=str(error)) from error


def get_workspace_client_dependency(timeout: int = 30):
    """Returns the actual dependency function for FastAPI."""

    def _get_ws_client() -> Optional[WorkspaceClient]:
        """The actual FastAPI dependency function that gets the client."""
        client = get_workspace_client(timeout=timeout)
        return client

    return _get_ws_client

def build_user_token_workspace_client(host: str, token: str) -> WorkspaceClient:
    """Build a WorkspaceClient that authenticates with this user token only.

    auth_type="pat" makes the SDK use just this token and ignore the app's OAuth env
    vars (DATABRICKS_CLIENT_ID / DATABRICKS_CLIENT_SECRET / DATABRICKS_AUTH_TYPE)
    without touching os.environ, which concurrent service-principal builds read.
    """
    return WorkspaceClient(
        host=host,
        token=token,
        auth_type="pat",
        product="ontos",
        product_version=__version__,
    )


def get_obo_workspace_client(
    request: Request,
    settings: Optional[Settings] = None,
    timeout: int = 30
) -> WorkspaceClient:
    """Get a workspace client using the OBO (On-Behalf-Of) token from headers.

    This creates a workspace client using the user's access token from the
    x-forwarded-access-token header, allowing the app to perform operations
    on behalf of the user with their permissions.

    Uses user email as cache key to handle token refresh efficiently - when a user's
    token is refreshed, the old cached client is automatically replaced.

    Args:
        request: FastAPI request object containing headers
        settings: Application settings (optional, will be fetched if not provided)
        timeout: Timeout in seconds for API calls

    Returns:
        Workspace client instance configured with the user's token

    Raises:
        HTTPException: 403 with code ``user_token_required`` when the request has no
            x-forwarded-access-token. The app's own client is never returned in its
            place, except with ENV=LOCAL or OBO_ALLOW_SP_FALLBACK=true (see
            ``sp_fallback_allowed``).
    """
    from fastapi import HTTPException

    if settings is None:
        settings = get_settings()

    # Cleanup stale clients periodically
    _cleanup_client_cache()

    # Extract OBO token from header
    obo_token = request.headers.get('x-forwarded-access-token')

    if not obo_token:
        if sp_fallback_allowed(settings):
            logger.warning(
                "OBO token not found in request headers; ENV=LOCAL or "
                "OBO_ALLOW_SP_FALLBACK set, falling back to the app's service principal client"
            )
            return get_workspace_client(settings, timeout)
        raise_user_token_required()

    # Extract user email for stable cache key
    user_email = request.headers.get('X-Forwarded-Email') or request.headers.get('X-Forwarded-User')

    if not user_email:
        logger.warning("User email not found in headers, using token hash as cache key")
        # Fallback to token-based caching if no email available
        cache_key = f"obo_{_get_token_hash(obo_token)}"
    else:
        # Use email as cache key (stable across token refreshes)
        cache_key = f"user_{user_email}"

    token_hash = _get_token_hash(obo_token)

    # Check if we have a cached client for this user
    if cache_key in _CLIENT_CACHE:
        cached_client, cached_token_hash, _ = _CLIENT_CACHE[cache_key]

        # Check if token has changed (e.g., after refresh)
        if cached_token_hash == token_hash:
            # Same token, reuse client
            _CLIENT_CACHE[cache_key] = (cached_client, token_hash, time.time())
            logger.info(f"Reusing cached OBO workspace client for user: {user_email or 'unknown'}")
            return cached_client
        else:
            # Token changed, need to create new client
            logger.info(f"Token changed for user {user_email or 'unknown'}, creating new workspace client")

    # Log with obfuscated token
    masked_token = f"{obo_token[:4]}...{obo_token[-4:]}"
    logger.info(f"Initializing NEW OBO workspace client for user: {user_email or 'unknown'}, host: {settings.DATABRICKS_HOST}, token: {masked_token}, timeout: {timeout}s")

    client = build_user_token_workspace_client(settings.DATABRICKS_HOST, obo_token)

    # Verify connectivity and set telemetry headers
    # Use lighter verification for OBO tokens (skip cluster check due to limited scopes)
    verified_client = _verify_workspace_client(client, skip_cluster_check=True)

    caching_client = CachingWorkspaceClient(verified_client, timeout=timeout)

    # Store in cache with token hash for token change detection
    _CLIENT_CACHE[cache_key] = (caching_client, token_hash, time.time())

    return caching_client

