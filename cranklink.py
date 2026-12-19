"""Start CrankLink from a checkout without installing: python3 cranklink.py
(Installed with pip, run cranklink instead.)"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))
from crankimu.app import main  # noqa: E402

if __name__ == "__main__":
    main()
