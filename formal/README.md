# Storage authorization and measurement

The provider module is a library for a trusted service process. It neither
authenticates a caller nor provisions a principal. Keep the provider's root
session separate. Never use a root session's effective permissions as evidence
of an end user's native access.

Resolve the active organization, subject, immutable consumer binding and
canonical target from the service before calling `authorize`. Recheck the
grant and all ancestors on every request. The target must include the actual
provider instance and object, including namespace or project. Mark root,
system users and any unresolved target as protected. An unrecognized operation
is denied. Bind account and authorization operations to the SHA-256 digest
of the canonical request, including the target principal, role and full change.
Execute only the checked request and enforce native restrictions at execution.
Do not return provider secrets from native responses.

`Storage.lean` classifies selected native operations from the storagectl
schemas at strata-silica/storage-gitops revision
`5c3690afadb62e8321fb0d88196e8f63eaba0732`. Regenerate the decision table with

    lean +leanprover/lean4:v4.19.0 --run formal/Storage.lean > bifurcate_provider/storage.json

The decision columns correspond to no native operation, explicit native
denial and native permission. Only explicitly virtual actions use the first
column. Network errors and unsupported native versions must fail closed.
Rook account changes can alter Ceph capabilities and remain operator-only.
Rclone account actions concern the Bifurcate binding, never remote credentials.
For delegation, issue the grant only after `delegate` checks the parent and
separate authorization for the exact child. Revocation and grant persistence
remain the responsibility of the authority.

Construct `Meter` from server-side subscription records. Pass an authenticated
provider RPC callable accepting a procedure name and keyword parameters.
Use a stable, unique event identifier per observation, the original time
window, an exact decimal quantity in the bound unit and a SHA-256 evidence
digest. Retry the identical event after an uncertain result. The service
must retain the observation until acknowledged. A receipt confirms recording
only. Settlement and double-entry postings remain with Billing.

Check each mapped native ID against the pinned provider checkout with
`python formal/check_native.py /path/to/storage-gitops`.

## Harbor OCI execution

Call `bifurcate_provider.harbor.authorize_repository` immediately before
each pull or push. Generic `authorize` and `delegate` reject these actions.
Use a trusted resolver for all arguments. Never deserialize evidence supplied
by a tenant. Resolve the authenticated user or workload run to an exact
Scope with target `https://<registry>/<project>/<repository>`. The caller
must normalize the registry and repository, resolve the project ID on that
registry, and supply only current matching active bindings. A binding pins
the service instance UID, project, robot, action, subject and expiry.

Read the live registry.harbor.v1 instance and the matching project robot
from Harbor. Project credential verification confirms a list probe only.
Provide RepositoryAccess from a separately verified registry authorization
for the same robot, audience, repository and action. Pass None if unknown.
Never use the operator's own permissions. Missing effects, wildcard grants,
system robots and unresolved identities fail closed. The supported subset
uses lowercase DNS hosts without ports and canonical repository segments.
This library neither issues registry tokens nor handles passwords. Keep
execution inside the trusted provider and never give a shared robot secret
to an application. A successful decision permits only this operation.
