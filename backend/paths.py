import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("CONVERTER_DATA_DIR", ROOT / "data"))
UPLOADS, OUTPUTS, DB = DATA_DIR / "uploads", DATA_DIR / "outputs", DATA_DIR / "app.db"

for _d in (UPLOADS, OUTPUTS):
    _d.mkdir(parents=True, exist_ok=True)
