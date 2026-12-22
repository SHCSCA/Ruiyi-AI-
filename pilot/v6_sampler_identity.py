"""A unique public connection label for the preview's product scheduler."""
import os
import re
import secrets

from v6_deployment import DEPLOYMENT, ENV, STORE
from v6_release import require

SAMPLER_NAME = r"ruiyi-pg-live[1-9][0-9]{0,8}"
SAMPLER_INSTANCE = SAMPLER_NAME + r"-[0-9a-f]{24}"


def identify(db, ctx):
    """Bind the checked settings to this one lock holder, including on PID reuse."""
    base = os.environ.get("PGAPPNAME", "")
    if (os.environ.get(ENV) == DEPLOYMENT and ctx["stage"] == "preview"
            and ctx["store_id"].lower() == STORE and re.fullmatch(SAMPLER_NAME, base)):
        # The application role can see application_name, but other roles'
        # backend_start may be masked. This is a public, per-connection label.
        name = base + "-" + secrets.token_hex(12)
        require(db.execute("SELECT set_config('application_name',%s,false)", (name,)).fetchone()
                == (name,), "sampler_instance_not_set")
