"""The engine: what the service runs on, and what an app can run inside itself. Needs the extra, `multipaas[engine]`."""
try:
    import jsonschema, openai, pydantic, pydantic_ai  # noqa: E401, F401
except ImportError as error:
    raise ImportError('multipaas.engine needs the extra: pip install "multipaas[engine]"') from error
