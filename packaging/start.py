from pathlib import Path
from sys import path

path.insert(0, str(Path(__file__).resolve().parent))
from outreach.app import main

raise SystemExit(main())

