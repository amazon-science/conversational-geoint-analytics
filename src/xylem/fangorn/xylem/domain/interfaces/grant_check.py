"""Grant-check ports.

Warden decides dataset grants, and only the API layer holds a Warden client, so
domain services that need a grant decision take one of these callables and the
API layer supplies the implementation (``check_dataset_grant``).
"""

from collections.abc import Awaitable, Callable

from fangorn.heartwood.utils.context import RequestContext

# (context, dataset_id, action) -> whether the caller holds that dataset grant.
DatasetGrantCheck = Callable[[RequestContext, str, str], Awaitable[bool]]

# dataset_id -> whether the (already bound) caller may replace that object.
OverwriteCheck = Callable[[str], Awaitable[bool]]
