"""WFS client type definitions and namespace constants.

This module provides typed namespace definitions for WFS clients,
ensuring type safety and IDE support when working with XML namespaces
across different WFS versions.
"""

from typing import TypedDict


class WFSNamespaces(TypedDict, total=False):
    """Type definition for WFS namespace mappings.

    All keys are optional since different WFS versions use different
    namespace combinations. For example, WFS 1.0.0 doesn't use OWS,
    while WFS 2.0.0 uses FES instead of OGC for filters.

    Attributes:
        wfs: WFS namespace URI
        ows: OWS namespace URI (v1.1.0+)
        ogc: OGC filter namespace (v1.x)
        fes: FES filter namespace (v2.0.0)
        gml: GML namespace URI
        xsd: XSD namespace URI
    """

    wfs: str
    ows: str
    ogc: str
    fes: str
    gml: str
    xsd: str


XSD_NS = "http://www.w3.org/2001/XMLSchema"

WFS_100_NAMESPACES: WFSNamespaces = {
    "wfs": "http://www.opengis.net/wfs",
    "ogc": "http://www.opengis.net/ogc",
    "gml": "http://www.opengis.net/gml",
    "xsd": XSD_NS,
}

WFS_110_NAMESPACES: WFSNamespaces = {
    "wfs": "http://www.opengis.net/wfs",
    "ogc": "http://www.opengis.net/ogc",
    "ows": "http://www.opengis.net/ows",
    "gml": "http://www.opengis.net/gml",
    "xsd": XSD_NS,
}

WFS_200_NAMESPACES: WFSNamespaces = {
    "wfs": "http://www.opengis.net/wfs/2.0",
    "fes": "http://www.opengis.net/fes/2.0",
    "ows": "http://www.opengis.net/ows/1.1",
    "gml": "http://www.opengis.net/gml/3.2",
    "xsd": XSD_NS,
}
