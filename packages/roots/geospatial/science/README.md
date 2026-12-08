# fangorn-roots-geospatial-science

Composable spatiotemporal analytics for the Fangorn platform: kernel density
estimation, trajectory prediction, movement analysis and signal characterisation
over entity track data.

The library is computation only. It takes NumPy arrays and pandas frames and
returns arrays, frames and plain dicts — no service clients and no persistence
outside `_experiment`, which checkpoints to disk and is internal. Callers own data
access and presentation: `roots` wraps these functions as agent tools, and
`entmoot` exposes a subset to the code interpreter.

## Layout

`fangorn.roots.geospatial.science` is the single public package, and **the API is its subject
modules** — import from the subject that owns a function
(`from fangorn.roots.geospatial.science.signal import analyze_spatial`). Each subject's `__all__`
is its complete public surface.

**Discovery is `catalog()`**, which walks the subjects and reports every public
name with a one-line summary, generated from the code. `catalog()` for all of it,
`catalog("signal")` for one subject. Nothing has to be listed by hand, so nothing
can be missing — which is the point: a hand-maintained manifest silently rots as
the package grows, and this one had drifted to omit 22 names that production code
was already using (`upstream#734`).

The most-used primitives are also re-exported flat off the package root, for the
handful of names agent prompts cite directly. That set is a convenience and is
deliberately *not* exhaustive — adding to it is not how something becomes
discoverable.

| Module | Contents |
|---|---|
| `kde` | Composable kernels and the `ProductKDE` estimator |
| `signal` | Signal analysis: periodicity, autocorrelation, bandwidth choice |
| `density` | Grid evaluation, hotspots, region profiling, KDE metrics (PAI, PEI, AUC) |
| `movement` | Track segmentation, visits, corridors, dwell |
| `prediction` | Non-parametric trajectory prediction, route deviation scoring |
| `scoring` | Anomaly, pattern and entity scoring |
| `spatial` | Geodesy, H3 indexing, space-time correlation |
| `network` | OD matrices, graph metrics |
| `cells` | Per-cell time series and cycle detection |
| `stats` | Distribution comparison (KS, Mann-Whitney, Kuiper) |
| `schema` | Column vocabulary: `TrackSchema`, `resolve_col`, `resolve_cols` |
| `features` | Feature builders for ML pipelines |
| `_experiment` | Checkpointing, eval protocols. Internal: excluded from the wheel and from `catalog()` |

Subject, not layer, decides where a module sits: `signal` is not under `kde`
because none of it touches a kernel, and `cells` is not under `spatial` because
it builds time series. `tests/test_package_layering.py` holds that line;
`tests/test_public_surface.py` holds the surface contract above.

## Design conventions

Three conventions run through the package and are worth knowing before reading
any individual function.

**Analysis functions return continuous diagnostics plus a `kernel_params` dict**
that unpacks directly into a kernel constructor. The diagnostics are for the
caller to inspect; `kernel_params` is the machine-consumable summary:

```python
from fangorn.roots.geospatial.science.signal import analyze_spatial
from fangorn.roots.geospatial.science.kde import SpatialKernel

result = analyze_spatial(lats, lons)
result["density_cv"]  # diagnostic, for a human or a log
SpatialKernel(**result["kernel_params"])  # derived parameters, ready to use
```

**Degenerate data returns a neutral result rather than raising.** Too few points,
zero variance or an empty selection yield zeroed diagnostics and conservative
default kernel parameters, because callers analysing thousands of H3 cells should
not have to guard every call. A malformed *input contract* is different and does
raise: a missing required column raises `KeyError` naming the column
(`schema.py`), and unparseable timestamps raise `ValueError`
(`prediction/data.py`). The hotspot ranking metrics are a deliberate exception —
`pai`, `hit_rate` and `pei` raise on non-finite density instead of returning a
neutral score, because a neutral score there is indistinguishable from a real
measurement and these numbers are used to compare models; see
[`docs/hotspot_metrics.md`](docs/hotspot_metrics.md).

**Kernel parameters are derived from the data, not guessed.** The usual sequence
is to run the matching `analyze_*` function first and feed its `kernel_params`
into the kernel, rather than hard-coding a bandwidth or a period.

## Usage

```python
from fangorn.roots.geospatial.science.kde import ProductKDE, SpatialKernel, CyclicKernel

# Spatial only
kde = ProductKDE(
    kernels={"space": SpatialKernel(bandwidth_km=1.5).fit(lats, lons)},
    data={},
)

# Spatial with a temporal modulator
kde = ProductKDE(
    kernels={
        "space": SpatialKernel(bandwidth_km=1.5).fit(lats, lons),
        "time": CyclicKernel(periods=periods, composition="vonmises"),
    },
    data={"time": timestamps},
)
```

## Documentation

Per-function reference lives in the docstrings. These documents cover decisions
the code alone does not explain:

| Document | Covers |
|---|---|
| [`docs/cycle_detection.md`](docs/cycle_detection.md) | Why `analyze_periodicity` detrends, the derivation of the flat-input guard and its tolerance, and why gapped coverage switches to Lomb-Scargle |
| [`docs/trajectory_optimizations.md`](docs/trajectory_optimizations.md) | Vectorisation and caching on the `batch_lookup` / `predict_beam_batch` hot path, with benchmarks |
| [`docs/hotspot_metrics.md`](docs/hotspot_metrics.md) | Why `pei` replaced `fai`, why ranking metrics raise on non-finite density, and how top-K ties are settled |
| [`docs/density_scale.md`](docs/density_scale.md) | How to choose a bandwidth and a peak separation for the extent you are analysing, why both are scale-relative, and why `adaptive=True` does not substitute for choosing a bandwidth |

## Tests

Run from the repository root so the workspace environment is used:

```bash
uv run pytest packages/roots/geospatial/science/tests -q
```

Coverage has to go through `coverage run` rather than `pytest --cov`: under
Python 3.14 the `pytest-cov` plugin trips numpy's `cannot load module more than
once per process` guard at import time.

```bash
uv run coverage run --branch --source=packages/roots/geospatial/science/fangorn/roots/geospatial/science \
  -m pytest packages/roots/geospatial/science/tests -q
uv run coverage report --show-missing
```
