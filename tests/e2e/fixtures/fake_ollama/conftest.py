"""Register the 'docker' marker for the fake-ollama contract tests."""


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "docker: test builds and runs a docker container (skipped when docker is unavailable)",
    )
