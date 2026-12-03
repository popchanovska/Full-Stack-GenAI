import os

# The unit tests must not need a database, so stop the app migrating on startup
# before any settings are read.
os.environ.setdefault("RUN_MIGRATIONS_ON_STARTUP", "false")
