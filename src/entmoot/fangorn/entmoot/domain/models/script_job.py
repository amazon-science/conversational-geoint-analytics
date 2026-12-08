"""Script execution job payload for the Valkey stream.

Carries the script id, not the script body: the worker reads the row from its own
store at execution time, so a run always executes the current code rather than
whatever was current when the job was queued.
"""

from pydantic import Field

from fangorn.entmoot.domain.models.script_params import ScriptParamValue
from fangorn.heartwood.models.job import BaseJobPayload


class ScriptJobPayload(BaseJobPayload):
    """Internal job envelope for script execution (plans-as-code).

    Serialized at the API boundary, deserialized by the worker. The worker
    fetches the script from xylem using ``script_id``.
    """

    job_type: str = Field(default="script", description="Job type discriminator.")
    script_id: str = Field(description="Id of the script to run.")
    parameter_overrides: dict[str, ScriptParamValue] = Field(
        default_factory=dict,
        description="Override the script's saved parameter defaults at run time.",
    )
