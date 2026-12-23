"""Download a pinned nats-server release, check its SHA-256, and install the binary. Used by the Dockerfile.

    python fetch-nats.py VERSION SHA256 TARGET
"""

import hashlib
import sys
import tarfile
import time
import urllib.request
from io import BytesIO

version, sha256, target = sys.argv[1:4]
name = f"nats-server-v{version}-linux-amd64"
url = f"https://github.com/nats-io/nats-server/releases/download/v{version}/{name}.tar.gz"

for attempt in range(4):
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
        break
    except OSError as error:
        if attempt == 3:
            sys.exit(f"download failed: {error}")
        time.sleep(5 * (attempt + 1))

digest = hashlib.sha256(data).hexdigest()
if digest != sha256:
    sys.exit(f"{url}: SHA-256 is {digest}, expected {sha256}")
with tarfile.open(fileobj=BytesIO(data)) as tar:
    member = tar.extractfile(f"{name}/nats-server")
    with open(target, "wb") as out:
        out.write(member.read())
print(f"nats-server {version} -> {target}")
