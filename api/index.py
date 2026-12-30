import os
import sys

ROOT_DIRECTORY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIRECTORY not in sys.path:
    sys.path.insert(0, ROOT_DIRECTORY)

from app import app as app
