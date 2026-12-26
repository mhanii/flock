"""Flock tests. None of them opens windows on the screen of who runs them."""
import os

os.environ["FLOCK_NO_GUI"] = "1"
