"""Run the engine on Linux with the downloads the Mac app has (Apple Silicon), to check downloading and removing them:

  .venv/bin/python tests/run_mac_packages.py <throwaway folder> <port>

The real published files: the Kiriku Wolof model, and the libraries the Wolof and Chinese voices share. Linux can't
run them (they are mlx and macOS binaries), only download, unpack and remove them. Everything goes into the folder
given: settings and data in home/, the Hugging Face cache in hf/.
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# What mac/wolof_libs.sh wrote for the versions now in uv.lock: the app carries it, a checkout doesn't.
LIBS = {"id": "wolof-libs-7fbff2959944", "url": "https://hearchurch.com/download/wolof-libs-7fbff2959944.tar.gz",
        "sha256": "0c88b659f8597cdfcb7d7e70044fd520b7f35269fe73e68bfee930a942819f32", "size": 200624545}

if __name__ == "__main__":
    folder, port = Path(sys.argv[1]).resolve(), sys.argv[2]
    home = folder / "home"
    (home / "data").mkdir(parents=True, exist_ok=True)
    (home / "data" / f"overrides.{sys.platform}.json").write_text(json.dumps({"stt": {"engine": "mlx"}}))
    manifest = folder / "wolof_libs.json"
    manifest.write_text(json.dumps(LIBS))
    os.environ["HEARCHURCH_HOME"], os.environ["HF_HOME"] = str(home), str(folder / "hf")   # before app is imported
    os.chdir(REPO)
    sys.path.insert(0, str(REPO))
    from app import packages
    from app.__main__ import main

    packages.LIBS_MANIFEST = manifest
    sys.argv = ["app", "--no-browser", "--port", port]
    main()
