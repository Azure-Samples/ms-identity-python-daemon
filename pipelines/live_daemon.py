"""Run one sample CLI with protected credentials. Never forward child output."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID


def main(variant):
    root = Path(__file__).resolve().parents[1]
    script, = root.glob("*-Call-MsGraph-*/confidential_client_{}_sample.py".format(variant))
    with tempfile.TemporaryDirectory() as work:
        config = dict(client_id=str(UUID(os.environ["CLIENT_ID"])),
                      authority="https://login.microsoftonline.com/" + str(UUID(os.environ["TENANT_ID"])),
                      scope=["https://graph.microsoft.com/.default"],
                      endpoint="https://graph.microsoft.com/v1.0/users?$top=1&$select=id")
        if variant == "secret":
            config["secret"] = os.environ.pop("CLIENT_SECRET")
        elif variant == "certificate":
            pem = Path(work) / "key.pem"
            pem.write_text(os.environ.pop("PRIVATE_KEY"))
            config.update(thumbprint=os.environ["THUMBPRINT"], private_key_file=str(pem))
        else:
            raise ValueError("Unknown live scenario")
        params = Path(work) / "parameters.json"
        params.write_text(json.dumps(config))
        result = subprocess.run([sys.executable, str(script), str(params)], cwd=work,
                                capture_output=True, timeout=100)
        if result.returncode:
            raise RuntimeError("Sample failed (token or Graph request); output suppressed")
        prefix, _, body = result.stdout.partition(b"\n")
        if prefix.strip() != b"Graph API call result:" or not isinstance(json.loads(body)["value"], list):
            raise RuntimeError("Missing Graph users collection")


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1])
