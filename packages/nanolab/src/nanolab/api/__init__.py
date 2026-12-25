"""What a package outside NanoLab may import from it.

These names keep their meaning and signature within a minor version. Everything
else in `nanolab` can change without notice. Names that need the terminal
interface are in `nanolab.api.presentation`.
"""

from nanolab.application.execution import build_role_bindings
from nanolab.application.inputs import read_mapping
from nanolab.calibration import workload
from nanolab.config import EnvironmentConfig
from nanolab.core.prometheus import parse_prometheus
from nanolab.core.statistics import quantile
from nanolab.functions.catalog import resolve_function_definition
from nanolab.tasks.components.bootstrap import (
    base_provision_vars,
    retarget_bootstrap_operation,
)
from nanolab.tasks.infra.ansible import bundled_ansible_root, playbook_task
from nanolab.tasks.loadtest.prometheus import query_prometheus_range_series
from nanolab.tasks.managed_containers import inspect_managed_container
from nanolab.tasks.platform import (
    Platform,
    PlatformFunction,
    PlatformRequest,
    add_platform,
)
from nanolab.tasks.provisioning.providers import provider_for
from nanolab.tasks.provisioning.resources import provisioned_vm
from nanolab.tasks.recipes.workflow import (
    RecipeBinding,
    RecipeDistribution,
    assembled_recipe_distribution_resource,
    read_distribution,
    recipe_run_resource,
    require_validation_distribution,
)
from nanolab.tasks.resource_tasks import (
    acquire_now,
    call,
    release_call,
    release_now,
    resource_of,
)
from nanolab.tasks.telegram import telegram_observer_from_environment
from nanolab.tasks.vm.models import VmInfo, VmRequest, vm_remote_home
from nanolab.tasks.vm.orchestrator import VmOrchestrator
from nanolab.workspace.paths import (
    default_tool_paths,
    observability_assets,
    operator_workspace_root,
)
from nanolab.workspace.provenance import git_provenance
from nanolab.workspace.staging import stage_checkout

__all__ = [
    "EnvironmentConfig",
    "Platform",
    "PlatformFunction",
    "PlatformRequest",
    "RecipeBinding",
    "RecipeDistribution",
    "VmInfo",
    "VmOrchestrator",
    "VmRequest",
    "acquire_now",
    "add_platform",
    "assembled_recipe_distribution_resource",
    "base_provision_vars",
    "build_role_bindings",
    "bundled_ansible_root",
    "call",
    "default_tool_paths",
    "git_provenance",
    "inspect_managed_container",
    "observability_assets",
    "operator_workspace_root",
    "parse_prometheus",
    "playbook_task",
    "provider_for",
    "provisioned_vm",
    "quantile",
    "query_prometheus_range_series",
    "read_distribution",
    "read_mapping",
    "recipe_run_resource",
    "release_call",
    "release_now",
    "require_validation_distribution",
    "resolve_function_definition",
    "resource_of",
    "retarget_bootstrap_operation",
    "stage_checkout",
    "telegram_observer_from_environment",
    "vm_remote_home",
    "workload",
]
