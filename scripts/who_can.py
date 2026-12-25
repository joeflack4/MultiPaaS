"""Who can call, deploy and act as one Cloud Run service, and read its secrets (docs/security-check.md).

    python -m scripts.who_can SERVICE --project PROJECT --region REGION

It only reads, with your own gcloud sign-in, and never asks for a secret's value. Rights that come from the project and above count too.
"""
import argparse
import json
import re
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

Gcloud = Callable[..., Any]  # gcloud("run", "services", "describe", ...) -> what it says, as JSON
Grant = Tuple[str, str, str]  # (who, role, where it was given)

CALL = {"run.routes.invoke"}
DEPLOY = {"run.services.create", "run.services.update"}
# Each of these is a way to use the account's own rights
ACT = {"iam.serviceAccounts.actAs", "iam.serviceAccounts.getAccessToken", "iam.serviceAccounts.getOpenIdToken", "iam.serviceAccounts.signJwt",
       "iam.serviceAccounts.signBlob", "iam.serviceAccounts.implicitDelegation", "iam.serviceAccountKeys.create"}
READ = {"secretmanager.versions.access"}
GIVE = {"run.services.setIamPolicy", "secretmanager.secrets.setIamPolicy", "resourcemanager.projects.setIamPolicy", "resourcemanager.folders.setIamPolicy",
        "resourcemanager.organizations.setIamPolicy"}
# Google's own accounts for its own services. They are listed, and not warned about
GOOGLES = re.compile(r"@(gcp-sa-[\w-]+|serverless-robot-prod|compute-system|containerregistry|cloudservices)[\w.-]*\.gserviceaccount\.com$|"
                     r"^serviceAccount:service-\d+@")
SECRET_NAME = re.compile(r"KEY|TOKEN|PASSWORD|SECRET|DATABASE_URL|HEADERS|ALERT_URL")


class Failed(Exception):
    pass


def gcloud(*arguments: str) -> Any:
    done = subprocess.run(["gcloud", *arguments, "--format=json", "--quiet"], capture_output=True, text=True)
    if done.returncode:
        raise Failed((done.stderr.strip().splitlines() or ["gcloud failed"])[0])
    return json.loads(done.stdout or "null")


class Look:
    def __init__(self, ask: Gcloud, project: str) -> None:
        self.ask, self.project = ask, project
        self.roles: Dict[str, Optional[Set[str]]] = {}
        self.warnings: List[str] = []

    def warn(self, words: str) -> None:
        if words not in self.warnings:
            self.warnings.append(words)

    def read(self, what: str, *arguments: str) -> Any:
        """None if it can't be read, and that is said: a list with something missing must not look complete."""
        try:
            return self.ask(*arguments)
        except Failed as error:
            self.warn(f"NOT COMPLETE: {what} couldn't be read ({error})")
            return None

    def grants(self, policy: Any, where: str) -> List[Grant]:
        return [(who, one["role"], where + (f", only if {one['condition'].get('title', 'a condition')!r}" if one.get("condition") else ""))
                for one in (policy or {}).get("bindings", []) for who in one.get("members", [])]

    def permissions(self, role: str) -> Set[str]:
        if role not in self.roles:
            parts = role.split("/")
            where = ["--project", parts[1]] if parts[0] == "projects" else ["--organization", parts[1]] if parts[0] == "organizations" else []
            found = self.read(f"the role {role}", "iam", "roles", "describe", parts[-1] if where else role, *where)
            self.roles[role] = set(found.get("includedPermissions", [])) if found else None
        return self.roles[role] or set()

    def who(self, grants: List[Grant], wanted: Set[str]) -> List[Grant]:
        return sorted({one for one in grants if self.permissions(one[1]) & wanted})


def secrets_of(service: Dict[str, Any], project: str) -> List[Tuple[str, str]]:
    """(project, name) of each secret that the service gets, as a variable or a file."""
    template = service["spec"]["template"]
    aliases = dict(one.split(":", 1) for one in template.get("metadata", {}).get("annotations", {}).get("run.googleapis.com/secrets", "").split(",") if one)
    names = []
    for container in template["spec"].get("containers", []):
        names += [env["valueFrom"]["secretKeyRef"]["name"] for env in container.get("env", []) if "secretKeyRef" in env.get("valueFrom", {})]
    names += [volume["secret"]["secretName"] for volume in template["spec"].get("volumes", []) if "secret" in volume]
    found = set()
    for name in names:
        parts = aliases.get(name, name).split("/")
        found.add((parts[1], parts[3]) if len(parts) == 4 and parts[0] == "projects" else (project, parts[0]))
    return sorted(found)


def plain_secrets(service: Dict[str, Any]) -> List[str]:
    """Names of variables that look secret and are written into the service itself. Their values are never touched."""
    return sorted(env["name"] for container in service["spec"]["template"]["spec"].get("containers", []) for env in container.get("env", [])
                  if "value" in env and SECRET_NAME.search(env["name"]))


def account_of(who: str, project: str) -> Optional[str]:
    """The address, if it's a service account of this project (the default one of Compute Engine too)."""
    kind, _, address = who.partition(":")
    own = address.endswith((f"@{project}.iam.gserviceaccount.com", "-compute@developer.gserviceaccount.com", "@appspot.gserviceaccount.com"))
    return address if kind == "serviceAccount" and own else None


def look(name: str, project: str, region: str, ask: Gcloud = gcloud) -> Tuple[List[str], List[str]]:
    """(the report's lines, the warnings)"""
    found = Look(ask, project)
    where = ["--project", project, "--region", region]
    service = ask("run", "services", "describe", name, *where)  # Without this there is nothing to say
    account = service["spec"]["template"]["spec"].get("serviceAccountName", "")

    above = found.grants(found.read("the project's rights", "projects", "get-iam-policy", project), "from the project")
    for one in found.read("what is above the project", "projects", "get-ancestors", project) or []:
        kind = one.get("type")
        if kind in ("folder", "organization"):
            command = ["resource-manager", "folders"] if kind == "folder" else ["organizations"]
            above += found.grants(found.read(f"the {kind}'s rights", *command, "get-iam-policy", one["id"]), f"from the {kind}")
    on_service = found.grants(found.read("the service's rights", "run", "services", "get-iam-policy", name, *where), "on the service")

    lines = [f"Service {name}, project {project}, region {region}", f"Runs as {account or 'the default account'}"]

    def part(title: str, grants: List[Grant], also: Set[str] = frozenset()) -> None:
        lines.extend(["", title])
        lines.extend(f"  {who}  ({role}, {given})" + ("  [Google's own]" if GOOGLES.search(who) else "") + ("  [and can act as it]" if who in also else "")
                     for who, role, given in grants)
        if not grants:
            lines.append("  nobody that was found")
        for who, role, _ in grants:
            if who in ("allUsers", "allAuthenticatedUsers"):
                found.warn(f"{title}: {who}, so anyone on the internet" + ("" if who == "allUsers" else " with a Google account"))
            elif who.startswith("domain:"):
                found.warn(f"{title}: everyone at {who.removeprefix('domain:')}")
            elif who.startswith("principalSet:") and who.endswith("/*"):
                found.warn(f"{title}: every identity of a whole pool ({who})")
            elif who.startswith("principalSet:") and "repository_owner" in who:
                found.warn(f"{title}: any repository of one GitHub owner, not one repository (attribute {who.rpartition('attribute.')[2]})")

    anyone = service.get("metadata", {}).get("annotations", {}).get("run.googleapis.com/invoker-iam-disabled") == "true"
    if anyone:
        found.warn("The check of who may call it is switched off, so anyone on the internet can")
    part("Who can call it" + (": anyone, as the check is switched off. These also have the right" if anyone else ""), found.who(on_service + above, CALL))

    def of_account(address: str) -> List[Grant]:
        policy = found.read(f"the rights on {address}", "iam", "service-accounts", "get-iam-policy", address, "--project", project)
        keys = found.read(f"the keys of {address}", "iam", "service-accounts", "keys", "list", "--iam-account", address, "--managed-by", "user",
                          "--project", project)
        if keys:
            found.warn(f"{address} has {len(keys)} key file(s) that somebody made. Whoever holds one is this account")
        return found.who(found.grants(policy, "on the account") + above, ACT | {"iam.serviceAccounts.setIamPolicy"})

    if not account or account.endswith("-compute@developer.gserviceaccount.com"):
        found.warn("It runs as the project's default account, which other things use too and which often has wide rights")
    actors = of_account(account) if account else []

    deployers = found.who(on_service + above, DEPLOY)
    part("Who can deploy or change it (a new version also needs the right to act as its identity)", deployers, {who for who, _, _ in actors})
    part("Who can act as its identity", actors)

    secrets_found = secrets_of(service, project)
    for of_project, secret in secrets_found:
        policy = found.read(f"the rights on the secret {secret}", "secrets", "get-iam-policy", secret, "--project", of_project)
        inherited = above
        if of_project != project:
            inherited = found.grants(found.read(f"the rights of project {of_project}", "projects", "get-iam-policy", of_project), "from its project")
        readers = found.who(found.grants(policy, "on the secret") + inherited, READ)
        part(f"Who can read the secret {secret}", readers)
        for who, role, given in readers:
            if given.startswith("from") and not GOOGLES.search(who) and who != f"serviceAccount:{account}":
                found.warn(f"{who} can read secrets through a right that is {given} ({role}), so every secret there")
    if not secrets_found:
        lines.extend(["", "It gets no secrets from Secret Manager"])
    for variable in plain_secrets(service):
        found.warn(f"{variable} is written into the service as it is, not from Secret Manager: whoever may view the service reads it")

    part("Who can change who has rights (on the service, the secrets or the whole project), so can give them out", found.who(on_service + above, GIVE))

    # One step further: who can become an account that can deploy it or act as it
    others = sorted({address for who, _, _ in deployers + actors if (address := account_of(who, project)) and address != account})
    for address in others:
        part(f"Who can act as {address}, which is named above", of_account(address))

    for who, role, given in above:
        if role in ("roles/owner", "roles/editor") and who.startswith("serviceAccount:") and not GOOGLES.search(who):
            found.warn(f"{who} has {role} {given}: a service account with rights over nearly everything")
        if given.startswith("from") and not GOOGLES.search(who) and role not in ("roles/owner", "roles/editor") and found.permissions(role) & ACT:
            found.warn(f"{who} can act as every service account of the project ({role}, {given})")
    return lines, found.warnings


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("service")
    parser.add_argument("--project", required=True)
    parser.add_argument("--region", required=True)
    given = parser.parse_args()
    try:
        lines, warnings = look(given.service, given.project, given.region)
    except Failed as error:
        sys.exit(str(error))
    print("\n".join(lines))
    print("\nWarnings")
    print("\n".join(f"  - {one}" for one in warnings) or "  none")
    print("\nNot looked at: deny policies, organization policies, who is in a group or domain, and whether a condition holds, or what a GitHub identity pool lets in")


if __name__ == "__main__":
    main()
