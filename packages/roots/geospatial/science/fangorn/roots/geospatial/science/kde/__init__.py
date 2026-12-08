"""Product kernel density estimation — composable kernels and the estimator.

The algorithm the package is built on, and the only part of it that is
specifically about kernel density estimation: composable kernels and the
product estimator that multiplies them. Signal analysis
(which chooses kernel parameters from data) is :mod:`fangorn.roots.geospatial.science.signal`;
what to do with a fitted density is :mod:`fangorn.roots.geospatial.science.density`.
"""

from fangorn.roots.geospatial.science.kde.estimator import ProductKDE
from fangorn.roots.geospatial.science.kde.kernels import (
    CompositeCyclicDecayKernel,
    CyclicGaussianKernel,
    CyclicKernel,
    DecayKernel,
    GaussianKernel,
    Kernel,
    SpatialKernel,
    VonMisesKernel,
)

__all__ = [
    "CompositeCyclicDecayKernel",
    "CyclicGaussianKernel",
    "CyclicKernel",
    "DecayKernel",
    "GaussianKernel",
    "Kernel",
    "ProductKDE",
    "SpatialKernel",
    "VonMisesKernel",
]
