"""Entry point for PyInstaller and for running from source: python djvu-rescue.py [files or folders]"""
import sys

from djvu_rescue.app import main

if __name__ == "__main__":
    sys.exit(main())
