"""Run VerifyNativeViews inside Siemens' journal host."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import VerifyNativeViews

if VerifyNativeViews.main():
    raise RuntimeError("Native view verification failed; see views.json")
