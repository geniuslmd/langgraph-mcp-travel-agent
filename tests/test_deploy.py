"""The deploy config points at things that exist (render.yaml)."""
import importlib
import shlex
import subprocess
import sys

import yaml

from travel_agent.paths import ROOT


def _service() -> dict:
    (service,) = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))["services"]
    return service


def test_start_command_target_imports():
    # Regression: after the move to src/ the start command still said
    # `uvicorn web.app:app`, a ModuleNotFoundError on Render.
    argv = shlex.split(_service()["startCommand"])
    assert argv[0] == "uvicorn"
    module, attr = argv[1].split(":")
    # A fresh interpreter outside the checkout, as Render runs it after
    # `pip install -e .`: nothing may rely on the repo root being on sys.path.
    code = f"import importlib; m = importlib.import_module({module!r}); print(type(getattr(m, {attr!r})).__name__)"
    out = subprocess.run([sys.executable, "-c", code], cwd="/", capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "FastAPI"


def test_health_check_path_is_served():
    app = importlib.import_module("travel_agent.web.app").app
    assert _service()["healthCheckPath"] in {getattr(r, "path", None) for r in app.routes}


def test_build_command_files_exist():
    for word in shlex.split(_service()["buildCommand"]):
        if word.endswith(".txt"):
            assert (ROOT / word).is_file(), word


def test_constraints_pin_every_requirement_at_the_same_version():
    # The full pin set must agree with the direct pins, or pip refuses to
    # install on Render and in CI.
    def pins(name):
        lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
        return dict(line.split("==") for line in lines if "==" in line and not line.startswith("#"))

    constraints = {k.lower(): v for k, v in pins("constraints.txt").items()}
    for name in ("requirements.txt", "requirements-dev.txt"):
        for pkg, version in pins(name).items():
            assert constraints.get(pkg.lower()) == version, (name, pkg)
    assert "-c constraints.txt" in _service()["buildCommand"]
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "-c constraints.txt" in ci
