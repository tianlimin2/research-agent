"""独立 CLI：python -m modules.kb ...（等同于 ra kb ...）"""
import sys

from modules.cli import main

raise SystemExit(main(["kb", *sys.argv[1:]]))
