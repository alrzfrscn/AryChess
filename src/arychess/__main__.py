"""Allow ``python -m arychess``."""

from arychess.app import main

if __name__ == "__main__":
    raise SystemExit(main())
