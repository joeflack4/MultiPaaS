"""scripts/who_can.py, with made-up rights."""
from typing import Any, List

from scripts.who_can import Failed, look, secrets_of

PROJECT, ACCOUNT = "made-up", "shop@made-up.iam.gserviceaccount.com"
DEPLOYER = "deployer@made-up.iam.gserviceaccount.com"
ROLES = {
    "roles/run.invoker": ["run.routes.invoke"],
    "roles/run.developer": ["run.services.create", "run.services.update"],
    "roles/iam.serviceAccountUser": ["iam.serviceAccounts.actAs"],
    "roles/iam.workloadIdentityUser": ["iam.serviceAccounts.getAccessToken"],
    "roles/secretmanager.secretAccessor": ["secretmanager.versions.access"],
    "roles/owner": ["run.routes.invoke", "run.services.update", "iam.serviceAccounts.actAs", "resourcemanager.projects.setIamPolicy"],
    "roles/editor": ["run.services.update", "iam.serviceAccounts.actAs"],
    "roles/viewer": ["run.services.get"],
    "projects/made-up/roles/peek": ["secretmanager.versions.access"],
}


def binding(role: str, *members: str, **more: Any) -> dict:
    return {"role": role, "members": list(members), **more}


class Made:
    """gcloud, with made-up answers. Remembers what it was asked."""

    def __init__(self, project=(), service=(), accounts=None, secrets=None, account=ACCOUNT, env=(), annotations=None, keys=(), folder=()):
        self.asked: List[tuple] = []
        self.project, self.service, self.folder = list(project), list(service), list(folder)
        self.accounts, self.secrets, self.keys = accounts or {}, secrets or {}, list(keys)
        template = {"spec": {"serviceAccountName": account, "containers": [{"env": [
            {"name": "AGENTS_APP_KEY", "valueFrom": {"secretKeyRef": {"name": "app-key", "key": "latest"}}}, *env]}]}}
        self.described = {"metadata": {"annotations": annotations or {}}, "spec": {"template": template}}

    def __call__(self, *arguments: str) -> Any:
        self.asked.append(arguments)
        said = " ".join(arguments)
        if said.startswith("run services describe"):
            return self.described
        if said.startswith("run services get-iam-policy"):
            return {"bindings": self.service}
        if said.startswith("projects get-iam-policy"):
            return {"bindings": self.project}
        if said.startswith("projects get-ancestors"):
            return [{"type": "project", "id": PROJECT}, {"type": "folder", "id": "77"}]
        if said.startswith("resource-manager folders get-iam-policy"):
            return {"bindings": self.folder}
        if said.startswith("iam service-accounts get-iam-policy"):
            return {"bindings": self.accounts.get(arguments[3], [])}
        if said.startswith("iam service-accounts keys list"):
            return self.keys
        if said.startswith("secrets get-iam-policy"):
            return {"bindings": self.secrets.get(arguments[2], [])}
        if said.startswith("iam roles describe"):
            name = arguments[3] if "--project" not in arguments else f"projects/{PROJECT}/roles/{arguments[3]}"
            if name not in ROLES:
                raise Failed("No such role")
            return {"includedPermissions": ROLES[name]}
        raise AssertionError(said)


def part(lines: List[str], title: str) -> str:
    at = next(n for n, line in enumerate(lines) if line.startswith(title))
    return "\n".join(lines[at + 1:lines.index("", at) if "" in lines[at:] else len(lines)])


def test_it_lists_who_can_do_what_also_from_above_and_only_reads():
    made = Made(
        project=[binding("roles/owner", "user:boss@example.com"), binding("roles/run.developer", f"serviceAccount:{DEPLOYER}"),
                 binding("roles/viewer", "user:looker@example.com")],
        folder=[binding("projects/made-up/roles/peek", "group:auditors@example.com")],
        service=[binding("roles/run.invoker", "serviceAccount:app@other.iam.gserviceaccount.com")],
        accounts={ACCOUNT: [binding("roles/iam.serviceAccountUser", f"serviceAccount:{DEPLOYER}")],
                  DEPLOYER: [binding("roles/iam.workloadIdentityUser", "principalSet://pool/attribute.repository/me/app")]},
        secrets={"app-key": [binding("roles/secretmanager.secretAccessor", f"serviceAccount:{ACCOUNT}", condition={"title": "by day"})]})
    lines, warnings = look("shop", PROJECT, "somewhere", made)
    assert "app@other" in part(lines, "Who can call it") and "boss@" in part(lines, "Who can call it") and "looker" not in "\n".join(lines)
    deploys = part(lines, "Who can deploy or change it")
    assert f"{DEPLOYER}  (roles/run.developer, from the project)  [and can act as it]" in deploys and DEPLOYER in part(lines, "Who can act as its identity")
    readers = part(lines, "Who can read the secret app-key")
    assert f"{ACCOUNT}  (roles/secretmanager.secretAccessor, on the secret, only if 'by day')" in readers and "auditors@" in readers
    assert "from the folder" in readers and "boss@" not in readers  # The made-up owner role doesn't read secrets
    assert "boss@" in part(lines, "Who can change who has rights")
    assert "attribute.repository/me/app" in part(lines, f"Who can act as {DEPLOYER}")
    assert warnings == ["group:auditors@example.com can read secrets through a right that is from the folder (projects/made-up/roles/peek), "
                        "so every secret there"]
    verbs = {next(word for word in asked if word in ("describe", "list", "get-iam-policy", "get-ancestors")) for asked in made.asked}
    assert verbs == {"describe", "list", "get-iam-policy", "get-ancestors"} and not any("versions" in asked for asked in made.asked)


def test_it_warns_about_broad_rights():
    default = "123-compute@developer.gserviceaccount.com"
    made = Made(
        account=default,
        accounts={default: [binding("roles/iam.workloadIdentityUser", "principalSet://pool/attribute.repository_owner_id/5")]},
        project=[binding("roles/editor", f"serviceAccount:{default}", "serviceAccount:123@cloudservices.gserviceaccount.com"),
                 binding("roles/iam.serviceAccountUser", "domain:example.com"),
                 binding("roles/secretmanager.secretAccessor", "serviceAccount:other@made-up.iam.gserviceaccount.com"),
                 binding("roles/unknown", "user:someone@example.com")],
        service=[binding("roles/run.invoker", "allUsers")], keys=[{"name": "k"}],
        env=[{"name": "AGENTS_PASS_KEY", "value": "never-shown"}, {"name": "AGENTS_CLIENT", "value": "shop"}],
        annotations={"run.googleapis.com/invoker-iam-disabled": "true"})
    lines, warnings = look("shop", PROJECT, "somewhere", made)
    said = "\n".join(warnings)
    for wanted in ("allUsers, so anyone", "switched off", "everyone at example.com", "default account", f"{default} has roles/editor",
                   "1 key file(s)", "other@made-up", "AGENTS_PASS_KEY is written into the service", "NOT COMPLETE: the role roles/unknown",
                   "can act as every service account", "any repository of one GitHub owner"):
        assert wanted in said, wanted
    assert "never-shown" not in said + "\n".join(lines) and "AGENTS_CLIENT" not in said
    assert "cloudservices.gserviceaccount.com has" not in said and "Google's own" in "\n".join(lines)


def test_secrets_of_another_project_and_in_files():
    service = {"spec": {"template": {
        "metadata": {"annotations": {"run.googleapis.com/secrets": "short:projects/999/secrets/long-name"}},
        "spec": {"containers": [{"env": [{"name": "A", "valueFrom": {"secretKeyRef": {"name": "short", "key": "1"}}}]}],
                 "volumes": [{"secret": {"secretName": "in-a-file"}}]}}}}
    assert secrets_of(service, PROJECT) == [("999", "long-name"), ("made-up", "in-a-file")]
