"""独立 CLI：python -m modules.translator ...（等同于 ra translate ...）"""
import sys

from modules.cli import main

raise SystemExit(main(["translate", *sys.argv[1:]]))
