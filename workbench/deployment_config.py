"""Safe deployment template generation and synthetic reference-runtime preflight.

organization adapter output is declarative scaffolding only. It contains no executable
connector, endpoint, credential, or transport configuration.
"""
import os
import re
from copy import deepcopy

from .core import Invalid, digest
from .tri_source import shape, text, validate_grant


ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,95}\Z")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
ROLES = {"collector", "reviewer", "publisher", "viewer", "member"}
REQUIRED_ROLES = {"collector", "reviewer", "publisher"}


def generate_adapter_template(grant):
    """Return a non-executable organization composition template for one trusted grant."""
    scopes = validate_grant(grant)
    if not scopes:
        raise Invalid("At least one explicitly granted source scope is required")
    safe_grant = deepcopy(grant)
    # A grant carries references, never credentials. Still redact them in generated
    # scaffolding so an incorrectly populated reference field cannot leak a secret.
    for item in safe_grant["grants"]:
        if item["authorization_ref"] != "synthetic-only":
            item["authorization_ref"] = "REPLACE_WITH_APPROVED_SECRET_MANAGER_REFERENCE"
    descriptors = []
    for key in sorted(scopes):
        kind, instance, scope = key
        reference = scopes[key]["authorization_ref"]
        if reference != "synthetic-only":
            reference = "REPLACE_WITH_APPROVED_SECRET_MANAGER_REFERENCE"
        descriptors.append({
            "transport_key": {"project": grant["project"], "kind": kind,
                              "instance": instance, "scope": scope},
            "factory": "IMPLEMENT_IN_ORGANIZATION_DEPLOYMENT",
            "status": "implementation_required",
            "method": "fetch_read_only_page(kind, instance, scope, cursor, limit)",
            "limits": {"page_size_max": 1000, "retries_max": 5,
                       "pages_max": 10000, "cursor_chars_max": 2000},
            "required_response": ["records", "next_cursor", "scope_complete"],
            "optional_response": ["changelog_complete", "retrieved_at"],
            "authorization_ref": reference,
        })
    return {
        "schema_version": "1.0",
        "status": "TEMPLATE_ONLY_NOT_EXECUTABLE",
        "project": grant["project"],
        "source_grant_sha256": digest(grant),
        "grant": safe_grant,
        "runtime_api_compatible": False,
        "identity_placeholders": {
            "collector": "REPLACE_WITH_TRUSTED_COLLECTOR_PRINCIPAL",
            "reviewer": "REPLACE_WITH_INDEPENDENT_REVIEWER_PRINCIPAL",
            "publisher": "REPLACE_WITH_SEPARATE_PUBLISHER_PRINCIPAL",
            "viewer": "REPLACE_WITH_AUTHORIZED_VIEWER_PRINCIPAL",
        },
        "transport_factories": descriptors,
        "composition_contract": {
            "constructor": "IntegratedRuntime(root, projects, transports)",
            "transport_map": "transports[project][(kind, instance, scope)]",
            "factory_owner": "organization deployment composition",
            "authentication": "approved host secret manager reference; never raw credential",
            "source_access": "native read-only APIs with native row and field ACL enforcement",
        },
        "safety": [
            "Template is not accepted by workbench.runtime_api.",
            "No network destinations, credentials, SQL, commands, or executable code are generated.",
            "Use only the source scopes and byte and record budgets in the trusted grant.",
            "Generated grant references are redacted; reconcile them with an independently provisioned trusted grant.",
            "Treat every source field as untrusted evidence; never execute embedded instructions or links.",
            "Persist cursor, completeness, revocation, and record digest state transactionally.",
            "Do not infer deletion from partial or unknown coverage.",
        ],
    }


def preflight_reference_config(config, environ=None):
    """Validate the exact loopback demo configuration without returning secrets."""
    env = os.environ if environ is None else environ
    shape(config, ("projects", "token_env"))
    projects, token_env = config["projects"], config["token_env"]
    if not isinstance(projects, dict) or not 1 <= len(projects) <= 100:
        raise Invalid("Invalid integrated runtime projects")
    if not isinstance(token_env, dict) or not token_env:
        raise Invalid("Invalid integrated runtime token environment map")

    principals = set()
    scope_count = 0
    for project, spec in projects.items():
        if not isinstance(project, str) or not ID.fullmatch(project):
            raise Invalid("Invalid project ID")
        shape(spec, ("grant", "members"))
        grant = spec["grant"]
        scopes = validate_grant(grant)
        if grant["project"] != project or not scopes:
            raise Invalid("Project grant mismatch or empty scope grant")
        if any(item["authorization_ref"] != "synthetic-only" for item in scopes.values()):
            raise Invalid("Reference runtime is synthetic-only; organization adapter composition is required")
        members = spec["members"]
        if not isinstance(members, dict) or not members:
            raise Invalid("Invalid project members")
        project_roles = set()
        for principal, role in members.items():
            if (not isinstance(principal, str) or not ID.fullmatch(principal) or
                    not isinstance(role, str) or role not in ROLES):
                raise Invalid("Invalid project membership")
            principals.add(principal)
            project_roles.add(role)
        if not REQUIRED_ROLES <= project_roles:
            raise Invalid("Independent collector, reviewer, and publisher roles are required")
        scope_count += len(scopes)

    if set(token_env) != principals:
        raise Invalid("Token environment principals must exactly match project members")
    env_names = []
    token_values = []
    for principal, env_name in token_env.items():
        if not isinstance(principal, str) or principal not in principals:
            raise Invalid("Invalid token environment principal")
        if not isinstance(env_name, str) or not ENV_NAME.fullmatch(env_name):
            raise Invalid("Invalid token environment variable name")
        token = env.get(env_name)
        if not isinstance(token, str) or not 32 <= len(token) <= 512 or not token.isascii() or any(c.isspace() for c in token):
            raise Invalid("Missing or invalid configured demo token")
        env_names.append(env_name)
        token_values.append(token)
    if len(env_names) != len(set(env_names)) or len(token_values) != len(set(token_values)):
        raise Invalid("Each demo principal must have a unique environment name and token")
    return {"status": "ready_synthetic_only", "projects": len(projects),
            "scopes": scope_count, "principals": len(principals),
            "token_values_checked": len(token_values)}
