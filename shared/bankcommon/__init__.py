"""bankcommon - the microservice chassis shared by every service.

It contains only cross-cutting plumbing (logging, correlation IDs, structured
errors, an HTTP client with timeouts, identity headers, RabbitMQ events and a
transactional outbox). It contains NO business logic and NO data access to
another service's tables, so service boundaries stay intact.
"""

from .context import correlation_id_var, get_correlation_id, new_correlation_id  # noqa: F401
from .errors import APIError  # noqa: F401
