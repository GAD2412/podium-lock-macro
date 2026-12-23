"""Grader entrypoint. The race itself is traded by trader.py on the entrant's machine; this only ships the receipt."""
from pathlib import Path
import shutil

repo, results = Path(__file__).resolve().parent, Path("/output")

if __name__ == "__main__":
    results.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(repo / "PREDICTED.json", results / "PREDICTED.json")
