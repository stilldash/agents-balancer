"""hog.py under a name the default rules recognize as a generator script (rule `python-gen`)."""
import runpy
from pathlib import Path

runpy.run_path(str(Path(__file__).with_name("hog.py")), run_name="__main__")
