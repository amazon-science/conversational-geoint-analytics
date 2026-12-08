"""OGC-specific exception classes.

This module provides a hierarchy of exceptions for OGC operations,
enabling precise error handling and clear error messages.
"""


class OGCError(Exception):
    """Base exception for all OGC operations.

    All OGC-specific exceptions inherit from this class, allowing
    callers to catch all OGC errors with a single except clause.
    """

    pass


class WFSConnectionError(OGCError):
    """Failed to connect to WFS service.

    Raised when the HTTP connection to a WFS endpoint fails,
    times out, or returns an unexpected error.
    """

    pass


class WFSVersionError(OGCError):
    """WFS version negotiation failed.

    Raised when the server does not support any of the requested
    WFS versions, or when version auto-negotiation fails.
    """

    pass


class WFSDiscoveryError(OGCError):
    """WFS service discovery failed after retries or data-quality checks.

    Discovery is a launch-critical dependency: raised when startup cannot
    produce a usable service description (a reachable capabilities document
    advertising at least one layer) despite retries, so the server can fail
    to launch rather than come up healthy with no tools.
    """

    pass


class LayerNotFoundError(OGCError):
    """Requested layer does not exist.

    Raised when attempting to query or describe a layer that
    is not available on the WFS service.
    """

    pass


class FilterError(OGCError):
    """Invalid filter expression.

    Raised when a CQL or XML filter expression is malformed,
    references invalid properties, or cannot be processed.
    """

    pass


class PagingNotSupportedError(OGCError):
    """WFS service does not support paging.

    Raised when attempting to use pagination features on a
    WFS service that does not implement result paging.
    """

    pass


class CRSNotSupportedError(OGCError):
    """Coordinate reference system not supported.

    Raised when the requested CRS is not available for a layer.
    """

    pass


class OutputFormatNotSupportedError(OGCError):
    """Output format not supported by the WFS service.

    Raised when the requested output format (e.g., GeoJSON)
    is not available for the WFS operation.
    """

    pass


class OperationNotFoundError(OGCError):
    """WFS operation not supported.

    Raised when attempting to use a WFS operation that is
    not available on the service.
    """

    pass


class WFSConfigurationError(OGCError):
    """Invalid WFS configuration.

    Raised when the WFS configuration is invalid or incomplete.
    """

    pass


class InvalidGetFeatureResponse(OGCError):
    """Invalid response from GetFeature operation.

    Raised when the WFS service returns a response that cannot
    be parsed as a valid feature collection.
    """

    pass


class MissingWFSFilterError(OGCError):
    """Required filter is missing.

    Raised when a filter is required but not provided.
    """

    pass
