#!/usr/bin/env python3
"""Wrapper rétrocompatible vers te_audit.data (download_raw)."""
import sys
import urllib.request  # noqa: F401

from te_audit import data as _data


def download(url, dest, force=False, timeout=180):
    return _data.download(url, dest, force=force, timeout=timeout, urlopen_fn=urllib.request.urlopen)


build_targets = _data.build_targets
sha256_file = _data.sha256_file
validate_downloaded_file = _data.validate_downloaded_file


def main(argv=None):
    return _data.download_main(argv, urlopen_fn=urllib.request.urlopen)


if __name__ == "__main__":
    sys.exit(main())
