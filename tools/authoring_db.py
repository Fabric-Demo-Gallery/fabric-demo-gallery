import argparse
import base64
import json
import re
import sys
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

import certifi
import httpx
import psycopg
from azure.identity import AzureCliCredential
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.authoring_store import PostgresProjectStore


def initialize(host: str, database: str, administrator: str, tenant: str, service_name: str, service_object_id: str, *, access_token: str | None = None) -> None:
    UUID(tenant)
    UUID(service_object_id)
    if not host.endswith(".postgres.database.azure.com") or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-." for character in host):
        raise ValueError("Use the Azure PostgreSQL server's full hostname.")
    connection = f"postgresql://{quote(administrator, safe='')}@{host}/{quote(database, safe='')}?sslmode=verify-full"
    role_connection = f"postgresql://{quote(administrator, safe='')}@{host}/postgres?sslmode=verify-full"
    with ExitStack() as stack:
        credential = stack.enter_context(AzureCliCredential(tenant_id=tenant, process_timeout=10)) if access_token is None else None
        token = access_token or credential.get_token("https://ossrdbms-aad.database.windows.net/.default").token
        def connect():
            return psycopg.connect(connection, password=token, sslrootcert=certifi.where(), connect_timeout=10)
        with psycopg.connect(role_connection, password=token, sslrootcert=certifi.where(), connect_timeout=10, row_factory=psycopg.rows.dict_row) as session:
            existing = session.execute("SELECT * FROM pg_catalog.pgaadauth_list_principals(false) WHERE rolname = %s", (service_name,)).fetchone()
            if existing is None:
                session.execute("SELECT pg_catalog.pgaadauth_create_principal_with_oid(%s, %s, 'service', false, false)", (service_name, service_object_id))
            elif str({name.lower(): value for name, value in existing.items()}["objectid"]).lower() != service_object_id.lower():
                raise ValueError("The database role already belongs to another identity; no grants were changed.")
        store = PostgresProjectStore(connection, connection_factory=connect)
        store.initialize_schema()
        with connect() as session:
            identity = sql.Identifier(service_name)
            session.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database), identity))
            session.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(identity))
            session.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON authoring_projects, authoring_requests TO {}").format(identity))
        print("Authoring schema initialized and table-scoped identity access granted.")


def initialize_through_webapp(name: str, arguments: dict) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,58}", name):
        raise ValueError("Use an explicit App Service name.")
    with AzureCliCredential(tenant_id=arguments["tenant"], process_timeout=10) as credential:
        management = credential.get_token("https://management.azure.com/.default").token
        database_token = credential.get_token("https://ossrdbms-aad.database.windows.net/.default").token
        payload = base64.b64encode(json.dumps({"source": Path(__file__).read_text(), "arguments": arguments, "token": database_token}).encode()).decode()
        script = (
            "set -e\n"
            "root=$(mktemp -d /tmp/fdg-authoring-bootstrap.XXXXXX)\n"
            "tar --zstd -xf /home/site/wwwroot/output.tar.zst -C \"$root\" ./app ./antenv\n"
            "runtime=$(find /tmp/oryx/platforms/python -path '*/bin/python3' -print -quit)\n"
            "packages=$(find \"$root/antenv/lib\" -maxdepth 2 -type d -name site-packages -print -quit)\n"
            "test -n \"$runtime\" && test -n \"$packages\"\n"
            "cd \"$root\"\n"
            "LD_LIBRARY_PATH=\"$(dirname \"$(dirname \"$runtime\")\")/lib:${LD_LIBRARY_PATH:-}\" PYTHONPATH=\"$root:$packages\" \"$runtime\" - <<'PY'\n"
            "import base64, json\n"
            f"payload = json.loads(base64.b64decode({payload!r}))\n"
            "namespace = {'__name__': 'authoring_db_bootstrap', '__file__': '/tmp/tools/authoring_db.py'}\n"
            "exec(compile(payload['source'], '<authoring_db>', 'exec'), namespace)\n"
            "namespace['initialize'](**payload['arguments'], access_token=payload['token'])\n"
            "PY\n"
        )
        encoded = base64.b64encode(script.encode()).decode()
        command = f'bash -c "printf %s {encoded} | base64 -d | bash"'
        with httpx.Client(timeout=120, follow_redirects=False) as client:
            response = client.post(f"https://{name}.scm.azurewebsites.net/api/command", headers={"Authorization": f"Bearer {management}"}, json={"command": command, "dir": "/home"})
            response.raise_for_status()
            result = response.json()
        output = str(result.get("Output", ""))
        errors = str(result.get("Error", ""))
        for sensitive in (management, database_token, payload, encoded):
            output = output.replace(sensitive, "[REDACTED]")
            errors = errors.replace(sensitive, "[REDACTED]")
        if result.get("ExitCode") != 0:
            raise RuntimeError("Hosted database initialization failed: " + errors[-1800:])
        print(output.strip())


def main():
    parser = argparse.ArgumentParser(description="Initialize an approved authoring PostgreSQL database using Microsoft Entra authentication.")
    parser.add_argument("--host", required=True)
    parser.add_argument("--database", default="authoring")
    parser.add_argument("--administrator", required=True)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--service-name", required=True)
    parser.add_argument("--service-object-id", required=True)
    parser.add_argument("--through-webapp", help="Run the same bootstrap through an authorized App Service management connection when local database access is unavailable.")
    arguments = parser.parse_args()
    values = vars(arguments)
    webapp = values.pop("through_webapp")
    if webapp:
        initialize_through_webapp(webapp, values)
    else:
        initialize(**values)


if __name__ == "__main__":
    main()