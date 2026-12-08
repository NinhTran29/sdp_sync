import requests
import json
import os
from pathlib import Path
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
api_key = os.getenv("SDP_API_KEY")
if not api_key:
    raise RuntimeError("Missing required environment variable: SDP_API_KEY")

r = requests.get(
    'https://sdp.evn.com.vn/api/v3/requests/35698',
    headers={'authtoken': api_key}
)
data = r.json().get('request', {})

# Lay tat ca field co lien quan den sla hoac resolution
sla_keys = {k: v for k, v in data.items()
            if 'sla' in k.lower() or 'resolution' in k.lower() or 'ola' in k.lower()}

output = PROJECT_ROOT / "data" / "raw" / "sla_check.json"
output.parent.mkdir(parents=True, exist_ok=True)
with open(output, 'w', encoding='utf-8') as f:
    json.dump(sla_keys, f, indent=2, ensure_ascii=False)

print("Cac field SLA tim thay:")
for k, v in sla_keys.items():
    print(f"  {k}: {v}")
