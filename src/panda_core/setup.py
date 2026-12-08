"""`panda setup`: first-run wizard from an empty directory to a green doctor.

The order is fixed and idempotent: scaffold + init, resolve the API key without
ever echoing it, then run `doctor`. `--no-input` covers CI: it never prompts and
treats a missing key as a warning, because the key is only required to call a
model, not to have a valid workspace.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from panda_core.credentials import get_api_key, set_api_key
from panda_core.doctor import DoctorReport, run_doctor
from panda_core.init import InitResult, initialize_workspace
from panda_core.workspace import Workspace

AskKey = Callable[[str], str]


@dataclass
class SetupResult:
    root: Path
    init: InitResult
    model: str
    auth_source: str
    doctor: DoctorReport

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.doctor.ok,
            "root": str(self.root),
            "model": self.model,
            "auth_source": self.auth_source,
            "init": self.init.to_dict(),
            "doctor": self.doctor.to_dict(),
        }


def run_setup(
    root: Path,
    *,
    model: str | None = None,
    api_key: str | None = None,
    no_input: bool = False,
    ask_key: AskKey | None = None,
) -> SetupResult:
    """Scaffold, configure the key, and verify the workspace."""

    root = root.resolve()
    init = initialize_workspace(root, model=model, scaffold=True)
    workspace = Workspace.from_root(root)
    provider = workspace.config.provider

    auth_source = "skipped"
    if api_key:
        set_api_key(provider.name, api_key)
        auth_source = "provided"
    elif os.environ.get(provider.api_key_env):
        auth_source = "environment"
    elif get_api_key(provider.name):
        auth_source = "credential store"
    elif not no_input and ask_key is not None:
        entered = ask_key(provider.api_key_env)
        if entered:
            set_api_key(provider.name, entered)
            auth_source = "stored now"

    doctor = run_doctor(Workspace.from_root(root))
    return SetupResult(
        root=root,
        init=init,
        model=workspace.config.model,
        auth_source=auth_source,
        doctor=doctor,
    )


__all__ = ["SetupResult", "run_setup"]
