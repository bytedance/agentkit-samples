"""Direct MPA：通过独享网关创建 MPA Main Runtime、Worker Sandbox 与 AIDAP PG。"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from mpa import main  # noqa: E402

if __name__ == "__main__":
    main()
