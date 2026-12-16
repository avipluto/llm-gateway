"""Publish the committed project to a Hugging Face Docker Space.

    hf auth login                              (once, with a token that can write)
    python deploy/hf-space/publish.py          (creates or updates <you>/llm-gateway)

Uploads `git archive HEAD` (only committed files) with this folder's Dockerfile and
SPACE_README.md placed at the root, which is the layout Hugging Face expects.
The Space then rebuilds by itself. Set the GW_ADMIN_KEY secret in the Space settings.
"""
from __future__ import annotations

import argparse
import io
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="llm-gateway", help="Space name")
    args = parser.parse_args()

    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout
    if dirty.strip():
        print("Note: uncommitted changes are NOT published (only the last commit is).")

    api = HfApi()
    user = api.whoami()["name"]
    repo_id = f"{user}/{args.name}"
    api.create_repo(repo_id, repo_type="space", space_sdk="docker", exist_ok=True)

    archive = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, capture_output=True, check=True).stdout
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    with tempfile.TemporaryDirectory() as tmp:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(tmp, filter="data")
        shutil.copy(HERE / "Dockerfile", Path(tmp) / "Dockerfile")
        shutil.copy(HERE / "SPACE_README.md", Path(tmp) / "README.md")
        api.upload_folder(folder_path=tmp, repo_id=repo_id, repo_type="space",
                          commit_message=f"Deploy {commit}", delete_patterns="*")

    host = f"{user}-{args.name}".lower().replace("_", "-").replace(".", "-")
    print(f"Published {commit} to https://huggingface.co/spaces/{repo_id}")
    print(f"App URL (after the build finishes): https://{host}.hf.space")


if __name__ == "__main__":
    main()
