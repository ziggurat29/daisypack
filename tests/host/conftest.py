import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "src" / "tool"))
sys.path.insert(0, str(HERE))

PROFILE_DIR = ROOT / "src" / "stubs" / "daisy-seed" / "profiles"
SCRIPT = ROOT / "src" / "tool" / "daisypack.py"
