#!/usr/bin/env python3
"""Source checkout entry point. Installed commands use the same CLI."""

from cloudflare_images_migrator.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
