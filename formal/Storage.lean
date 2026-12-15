import Lean.Data.Json
open Lean

namespace Storage

inductive Plane where
  | resource | account | authorization | root
  deriving DecidableEq, Repr

inductive Source where
  | native | bifurcate
  deriving DecidableEq, Repr

structure Rule where
  provider : String
  operation : String
  plane : Plane
  source : Source := .native

def classify (provider : String) (plane : Plane) (ops : List String)
    (source : Source := .native) : List Rule :=
  ops.map fun op => ⟨provider, op, plane, source⟩

-- Capabilities and keys in Ceph CRDs must never be editable as ordinary profiles.
def rules : List Rule :=
  classify "harbor" .resource ["oci.pull", "oci.push"] ++
  classify "harbor" .resource ["getArtifact", "listAccessories", "deleteArtifact"] ++
  classify "harbor" .account ["getUser", "updateUserProfile", "getProjectMember", "GetRobotByID"] ++
  classify "harbor" .authorization ["createProjectMember", "updateProjectMember", "deleteProjectMember"] ++
  classify "harbor" .root ["setUserSysAdmin", "deleteUser", "createUser", "updateUserPassword",
    "setCliSecret", "CreateRobot", "UpdateRobot", "RefreshSec", "DeleteRobot"] ++
  ["CephClient", "CephObjectStoreUser"].flatMap (fun kind =>
    let op := fun verb => verb ++ "CephRookIoV1Namespaced" ++ kind
    classify "rook" .account [op "read"] ++
    classify "rook" .root (["create", "replace", "patch", "delete"].map op)) ++
  classify "rclone" .resource ["downloadFile", "uploadFile"] ++
  classify "rclone" .account ["account.read", "account.disable"] .bifurcate ++
  ["rook", "rclone", "harbor"].flatMap (fun provider =>
    classify provider .authorization ["grant", "revoke"] .bifurcate)

def allowed (plane : Plane) (source : Source) (grant : Bool) (native : Option Bool) : Bool :=
  plane != .root && grant && match source with
  | .native => native == some true
  | .bifurcate => native.isNone

theorem rootReserved (s : Source) (g : Bool) (n : Option Bool) :
    allowed .root s g n = false := by cases s <;> simp [allowed]

theorem noFallbackOnDenial (p : Plane) (s : Source) (g : Bool) :
    allowed p s g (some false) = false := by cases s <;> simp [allowed]

theorem missingGrant (p : Plane) (s : Source) (n : Option Bool) :
    allowed p s false n = false := by cases s <;> simp [allowed]

-- A project robot is only an upper bound. The repository decision must
-- come from the same execution identity and exact repository.
def repositoryAllowed (ready bound grant robot : Bool) (repository : Option Bool) :=
  allowed .resource .native (ready && bound && grant && robot) repository

theorem repositoryRequiresBoth (r b g a : Bool) (n : Option Bool) :
    repositoryAllowed r b g a n = true ↔
      r = true ∧ b = true ∧ g = true ∧ a = true ∧ n = some true := by
  simp [repositoryAllowed, allowed, and_assoc]

def exportRule (r : Rule) : Json :=
  let plane := match r.plane with
    | .resource => "resource" | .account => "account"
    | .authorization => "authorization" | .root => "root"
  let decisions := [none, some false, some true].map (allowed r.plane r.source true)
  Json.mkObj [("provider", toJson r.provider), ("operation", toJson r.operation),
    ("plane", toJson plane), ("decisions", toJson decisions)]

end Storage

def main : IO Unit := IO.println (toJson (Storage.rules.map Storage.exportRule)).pretty
