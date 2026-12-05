"""独立 CLI：python -m modules.summarizer ...（等同于 ra summarize ...）"""
import sys

from modules.cli import main

raise SystemExit(main(["summarize", *sys.argv[1:]]))
