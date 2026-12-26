#!/usr/bin/env python3
"""Sets up what a client's node needs in Google Cloud and Postgres, once, for the owner of the accounts (docs/clients.md).

    python scripts/setup_client.py NAME --database-from SECRET --model-key-from SECRET --dry-run    # Shows each change, makes none
    python scripts/setup_client.py NAME --database-from SECRET --model-key-from SECRET

--database-from: a secret with the owner's address of a Neon project. The client gets a database and a user of its own there.
--model-key-from: a secret whose newest value is copied. Better: a key of the client's own, saved as NAME-agents-model-key before.
Nothing secret is printed or in the process list. Running it again changes only what is missing. It deletes nothing.
"""
import argparse
import asyncio
import json
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit, urlunsplit

import asyncpg

PROJECT, REGION, REPO = "portfolio-demos-517703", "us-central1", "joeflack4/MultiPaaS"
PROVIDER, ATTRIBUTE = "multipaas-clients", "multipaas_clients_repository_id"
WORKFLOW = f"{REPO}/.github/workflows/clients.yml@refs/heads/main"
HELLO = "us-docker.pkg.dev/cloudrun/container/hello"


def run(*command: str, value: str | None = None, may_fail: bool = False) -> str | None:
    done = subprocess.run(command, input=value, text=True, capture_output=True)
    if done.returncode and not may_fail:
        sys.exit(f"{' '.join(command[:5])} failed: {done.stderr.strip()[:400]}")
    return None if done.returncode else done.stdout.strip()


def gcloud(*words: str, **more) -> str | None:
    return run("gcloud", *words, "--project", PROJECT, "--quiet", **more)


class Setup:
    def __init__(self, name: str, dry: bool):
        self.name, self.dry = name, dry
        self.node, self.sa, self.deployer = f"{name}-agents", self.account(f"{name}-agents"), self.account(f"{name}-deploy")

    @staticmethod
    def account(short: str) -> str:
        return f"{short}@{PROJECT}.iam.gserviceaccount.com"

    def change(self, what: str, *words: str, **more) -> None:
        print(("would: " if self.dry else "") + what)
        if not self.dry:
            for wait in (5, 10, 20, None):  # A new account isn't known everywhere at once
                if gcloud(*words, may_fail=wait is not None, **more) is not None:
                    return
                time.sleep(wait)

    def secret(self, name: str, value) -> None:
        if gcloud("secrets", "describe", name, may_fail=True) is None:
            self.change(f"save the secret {name}", "secrets", "create", name, "--data-file=-", "--replication-policy=automatic",
                        value="" if self.dry else value())

    def make_account(self, short: str, shown: str) -> None:
        if gcloud("iam", "service-accounts", "describe", self.account(short), may_fail=True) is None:
            self.change(f"make the account {short}", "iam", "service-accounts", "create", short, "--display-name", shown)

    async def database(self, owner_url: str) -> str:
        """A database of its own, with pgvector. Its user can't open any other database's tables."""
        name, password, parts = self.node.replace("-", "_"), secrets.token_hex(24), urlsplit(owner_url)
        direct = parts._replace(netloc=parts.netloc.replace("-pooler.", "."), query="sslmode=require")  # Not through the pool
        owner = await asyncpg.connect(urlunsplit(direct), timeout=30)
        try:
            if await owner.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
                sys.exit(f"The database {name} exists already, but its address isn't saved")
            known = await owner.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", name)
            await owner.execute(f"{'ALTER' if known else 'CREATE'} ROLE {name} LOGIN PASSWORD '{password}'")
            await owner.execute(f"GRANT {name} TO CURRENT_USER")
            await owner.execute(f"CREATE DATABASE {name} OWNER {name}")
            await owner.execute(f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC")
        finally:
            await owner.close()
        own = await asyncpg.connect(urlunsplit(direct._replace(path=f"/{name}")), timeout=30)
        try:
            await own.execute("CREATE EXTENSION IF NOT EXISTS vector")
        finally:
            await own.close()
        return urlunsplit(parts._replace(netloc=f"{name}:{password}@{parts.netloc.rpartition('@')[2]}", path=f"/{name}", query="sslmode=require"))

    def all(self, database_from: str, model_key_from: str) -> None:
        def newest(secret: str) -> str:
            return gcloud("secrets", "versions", "access", "latest", "--secret", secret)

        for key in ("app-key", "pass-key"):
            self.secret(f"{self.node}-{key}", lambda: secrets.token_hex(32))
        self.secret(f"{self.node}-database-url", lambda: asyncio.run(self.database(newest(database_from))))
        self.secret(f"{self.node}-model-key", lambda: newest(model_key_from))
        self.make_account(self.node, f"{self.name}: agent service")
        self.make_account(f"{self.name}-deploy", f"{self.name}: deploys its agent service from GitHub")
        if gcloud("artifacts", "repositories", "describe", self.node, "--location", REGION, may_fail=True) is None:
            self.change(f"make the registry {self.node}", "artifacts", "repositories", "create", self.node, "--location", REGION,
                        "--repository-format", "docker", "--description", f"Images of {self.name}'s agent service")
        for key in ("app-key", "pass-key", "database-url", "model-key"):
            self.change(f"let the service read {self.node}-{key}", "secrets", "add-iam-policy-binding", f"{self.node}-{key}",
                        "--member", f"serviceAccount:{self.sa}", "--role", "roles/secretmanager.secretAccessor")
        if gcloud("run", "services", "describe", self.node, "--region", REGION, may_fail=True) is None:
            # Google's "hello" page until the first deploy. Made here, so that the deploy account never needs the right to make services
            self.change(f"make the service {self.node}", "run", "deploy", self.node, "--image", HELLO, "--service-account", self.sa,
                        "--no-invoker-iam-check", "--min-instances", "0", "--max-instances", "1", "--region", REGION)
        member = f"serviceAccount:{self.deployer}"
        self.change("let the deploy account act as the service", "iam", "service-accounts", "add-iam-policy-binding", self.sa,
                    "--member", member, "--role", "roles/iam.serviceAccountUser")
        self.change("let it change this service", "run", "services", "add-iam-policy-binding", self.node, "--region", REGION,
                    "--member", member, "--role", "roles/run.developer")
        self.change("let it push to this registry", "artifacts", "repositories", "add-iam-policy-binding", self.node, "--location", REGION,
                    "--member", member, "--role", "roles/artifactregistry.writer")
        self.sign_in()

    def sign_in(self) -> None:
        """GitHub signs in without a key: only this repo, only main, only the clients' workflow."""
        number = run("gcloud", "projects", "describe", PROJECT, "--format=value(projectNumber)")
        repo = run("gh", "api", f"repos/{REPO}", "--jq", ".id")
        pool = f"projects/{number}/locations/global/workloadIdentityPools/github"
        rule = (f"assertion.repository_id == '{repo}' && assertion.ref == 'refs/heads/main' && assertion.event_name == 'workflow_dispatch' && "
                f"assertion.workflow_ref == '{WORKFLOW}'")
        at = ("--workload-identity-pool", "github", "--location", "global")
        found = gcloud("iam", "workload-identity-pools", "providers", "describe", PROVIDER, *at, "--format=json", may_fail=True)
        if found is None:
            self.change(f"make the sign-in rule {PROVIDER}", "iam", "workload-identity-pools", "providers", "create-oidc", PROVIDER, *at,
                        "--issuer-uri", "https://token.actions.githubusercontent.com/", "--attribute-condition", rule,
                        "--attribute-mapping", f"google.subject=assertion.sub,attribute.{ATTRIBUTE}=assertion.repository_id")
        elif json.loads(found).get("attributeCondition") != rule:
            sys.exit(f"The sign-in rule {PROVIDER} isn't as expected. Look at it first")
        self.change("let that workflow act as the deploy account", "iam", "service-accounts", "add-iam-policy-binding", self.deployer,
                    "--role", "roles/iam.workloadIdentityUser", "--member", f"principalSet://iam.googleapis.com/{pool}/attribute.{ATTRIBUTE}/{repo}")
        print(("would: " if self.dry else "") + "set the repo variable CLIENTS_WIF_PROVIDER")
        if not self.dry:
            run("gh", "variable", "set", "CLIENTS_WIF_PROVIDER", "--repo", REPO, "--body", f"{pool}/providers/{PROVIDER}")
        print(f"\nNext: clients/{self.name}.json, its name in the repo variable CLIENTS_DEPLOY, and gh workflow run clients.yml")
        print(f"Its address: https://{self.node}-{number}.{REGION}.run.app")


if __name__ == "__main__":
    ask = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ask.add_argument("name")
    ask.add_argument("--database-from", required=True)
    ask.add_argument("--model-key-from", required=True)
    ask.add_argument("--dry-run", action="store_true")
    given = ask.parse_args()
    if not re.fullmatch(r"[a-z][a-z0-9]*(-[a-z0-9]+)*", given.name) or not 2 <= len(given.name) <= 23 or "agents" in given.name:
        sys.exit("The name needs 2 to 23 small letters, digits and dashes, without the word agents")
    Setup(given.name, given.dry_run).all(given.database_from, given.model_key_from)
