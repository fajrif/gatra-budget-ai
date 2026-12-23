import os

# Tests must not depend on the developer's .env. Environment variables beat .env,
# so these values win during pytest even when .env holds other ones.
os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("JWT_SECRET", "test-secret")
