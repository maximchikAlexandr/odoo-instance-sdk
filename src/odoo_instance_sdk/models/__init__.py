"""Public typed models re-exported from domain submodules."""

from __future__ import annotations  # noqa: I001 -- keep typed model literal re-exports grouped; remove when Ruff supports grouped aliases.

from odoo_instance_sdk.models._literals import (
    ClusterUnavailabilityReason as ClusterUnavailabilityReason,
    ModuleJsonValue as ModuleJsonValue,
    ServerUnavailabilityReason as ServerUnavailabilityReason,
)
from odoo_instance_sdk.models.backup import *  # noqa: F403
from odoo_instance_sdk.models.browser_login import *  # noqa: F403
from odoo_instance_sdk.models.bug_report import *  # noqa: F403
from odoo_instance_sdk.models.command import *  # noqa: F403
from odoo_instance_sdk.models.config import *  # noqa: F403
from odoo_instance_sdk.models.database_inventory import *  # noqa: F403
from odoo_instance_sdk.models.database import *  # noqa: F403
from odoo_instance_sdk.models.debug import *  # noqa: F403
from odoo_instance_sdk.models.deps import *  # noqa: F403
from odoo_instance_sdk.models.footprint import *  # noqa: F403
from odoo_instance_sdk.models.git import *  # noqa: F403
from odoo_instance_sdk.models.inspection import *  # noqa: F403
from odoo_instance_sdk.models.logs import *  # noqa: F403
from odoo_instance_sdk.models.module import *  # noqa: F403
from odoo_instance_sdk.models.mail import *  # noqa: F403
from odoo_instance_sdk.models.monitor import *  # noqa: F403
from odoo_instance_sdk.models.postgres import *  # noqa: F403
from odoo_instance_sdk.models.process_inventory import *  # noqa: F403
from odoo_instance_sdk.models.project_removal import *  # noqa: F403
from odoo_instance_sdk.models.runtime import *  # noqa: F403
from odoo_instance_sdk.models.scaffold import *  # noqa: F403
from odoo_instance_sdk.models.testing import *  # noqa: F403
from odoo_instance_sdk.models.update import *  # noqa: F403
