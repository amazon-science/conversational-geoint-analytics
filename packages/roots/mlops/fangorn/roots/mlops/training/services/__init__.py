"""MLOps service layer.

Pure-logic modules for tool handlers — Job manifest construction,
workspace-scoping helpers, status polling, log extraction, response
shaping, MLflow signature conversion. Each module is importable from
unit tests without standing up the full FangornMCP server or its
lifespan-initialised clients.
"""
