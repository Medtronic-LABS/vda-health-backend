"""Python-generated key material for the ECDH differential fixture (run with the vda-backend-fastapi venv)."""

import json
import sys

from app.modules.clinical.abdm_gateway import AbdmEcdhService

svc = AbdmEcdhService()
out = {"hiu": [svc.generate_key_pair() for _ in range(3)], "sender": [svc.generate_key_pair() for _ in range(3)]}
with open(sys.argv[1], "w") as fh:
    json.dump(out, fh, indent=1)
