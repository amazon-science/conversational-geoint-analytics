"""WFS (Web Feature Service) client implementations."""

from fangorn.roots.geospatial.ogc.clients.wfs.base import WFSClient
from fangorn.roots.geospatial.ogc.clients.wfs.factory import WFSClientFactory
from fangorn.roots.geospatial.ogc.clients.wfs.v100 import WFS100Client
from fangorn.roots.geospatial.ogc.clients.wfs.v110 import WFS110Client
from fangorn.roots.geospatial.ogc.clients.wfs.v200 import WFS200Client

__all__ = [
    "WFSClient",
    "WFSClientFactory",
    "WFS100Client",
    "WFS110Client",
    "WFS200Client",
]
