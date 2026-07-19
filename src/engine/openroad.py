from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
import subprocess
import tempfile
import os
from typing import Dict, Iterable, List

from parser.verilog_writer import write_file


class OpenRoadError(RuntimeError):
    pass


@dataclass(frozen=True)
class OpenRoadStep:
    operation: str
    args: Dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class OpenRoadPlan:
    steps: List[OpenRoadStep]


@dataclass(frozen=True)
class OpenRoadResult:
    ok: bool
    output: str
    script: str
    returncode: int


REPORT_OPERATIONS = {"check_setup", "report_checks", "report_tns", "report_wns"}
ALLOWED_OPERATIONS = REPORT_OPERATIONS | {"report_design_area", "report_floating_nets"}


def validate_plan(plan: OpenRoadPlan) -> OpenRoadPlan:
    if not isinstance(plan, OpenRoadPlan) or not plan.steps:
        raise OpenRoadError("OpenROAD plan must contain at least one step")
    if len(plan.steps) > 8:
        raise OpenRoadError("OpenROAD plan exceeds the eight-step safety limit")
    for step in plan.steps:
        if step.operation not in ALLOWED_OPERATIONS:
            raise OpenRoadError(f"Unsupported OpenROAD operation: {step.operation}")
        if step.args:
            raise OpenRoadError(f"Operation {step.operation} does not accept arguments")
    return plan


def timing_plan() -> OpenRoadPlan:
    return OpenRoadPlan([
        OpenRoadStep("check_setup"),
        OpenRoadStep("report_checks"),
        OpenRoadStep("report_wns"),
        OpenRoadStep("report_tns"),
    ])


def design_check_plan() -> OpenRoadPlan:
    return OpenRoadPlan([OpenRoadStep("check_setup"), OpenRoadStep("report_floating_nets")])


def _safe_tcl_path(path: Path) -> str:
    text = str(path.resolve())
    if any(ch in text for ch in "{}\n\r\0"):
        raise OpenRoadError(f"Unsafe Tcl path: {path}")
    return "{" + text + "}"


def _operation_tcl(step: OpenRoadStep) -> Iterable[str]:
    if step.operation == "check_setup":
        return ["check_setup"]
    if step.operation == "report_checks":
        return ["report_checks"]
    if step.operation == "report_tns":
        return ["report_tns"]
    if step.operation == "report_wns":
        return ["report_wns"]
    if step.operation == "report_design_area":
        return ["report_design_area"]
    if step.operation == "report_floating_nets":
        return ["report_floating_nets"]
    raise OpenRoadError(f"Unsupported OpenROAD operation: {step.operation}")


class OpenRoadEngine:
    """Validated, single-process OpenROAD Tcl backend.

    LLM output never enters Tcl. The LLM selects typed operations; this class
    validates them and emits the fixed command spellings documented by OpenROAD.
    """

    def __init__(self, config, base_dir: Path):
        self.config = config
        self.base_dir = Path(base_dir).resolve()

    @property
    def binary(self):
        configured = self.config.openroad_binary
        path = Path(configured)
        if path.is_absolute() or path.parent != Path("."):
            return str(self.config.resolve_openroad_path(configured))
        return shutil.which(configured)

    def availability(self):
        if not self.config.openroad_enabled:
            return False, "OpenROAD is disabled in config"
        if not self.binary or not Path(self.binary).is_file() or not os.access(self.binary, os.X_OK):
            return False, f"OpenROAD executable not found: {self.config.openroad_binary}"
        liberty = self.config.resolve_openroad_path(self.config.openroad_liberty)
        lef = self.config.resolve_openroad_path(self.config.openroad_lef)
        missing = [label for label, path in (("liberty", liberty), ("lef", lef)) if not path or not path.is_file()]
        if missing:
            return False, "OpenROAD requires configured files: " + ", ".join(missing)
        return True, "available"

    def build_script(self, plan: OpenRoadPlan, verilog: Path, top: str) -> str:
        validate_plan(plan)
        liberty = self.config.resolve_openroad_path(self.config.openroad_liberty)
        lef = self.config.resolve_openroad_path(self.config.openroad_lef)
        sdc = self.config.resolve_openroad_path(self.config.openroad_sdc)
        if not liberty or not liberty.is_file() or not lef or not lef.is_file():
            raise OpenRoadError("OpenROAD analysis requires valid Liberty and LEF files")
        if not top or not top.replace("_", "a").isalnum():
            raise OpenRoadError(f"Unsafe top module name: {top}")
        lines = [
            "set exit_on_error 1",
            "set file_continue_on_error 0",
            f"read_lef {_safe_tcl_path(lef)}",
            f"read_liberty {_safe_tcl_path(liberty)}",
            f"read_verilog {_safe_tcl_path(verilog)}",
            f"link_design {top}",
        ]
        if sdc:
            if not sdc.is_file():
                raise OpenRoadError(f"Configured SDC file does not exist: {sdc}")
            lines.append(f"read_sdc {_safe_tcl_path(sdc)}")
        for step in plan.steps:
            lines.extend(_operation_tcl(step))
        return "\n".join(lines) + "\n"

    def run(self, plan: OpenRoadPlan, design) -> OpenRoadResult:
        available, reason = self.availability()
        if not available:
            raise OpenRoadError(reason)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="cada_openroad_", dir=self.base_dir) as temp:
            temp_dir = Path(temp)
            verilog = temp_dir / "current_design.v"
            script_path = temp_dir / "plan.tcl"
            write_file(design, verilog)
            script = self.build_script(plan, verilog, design.module)
            script_path.write_text(script)
            try:
                proc = subprocess.run(
                    [str(self.binary), "-no_init", "-no_splash", "-exit", str(script_path)],
                    cwd=self.base_dir,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=self.config.openroad_timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise OpenRoadError(f"OpenROAD timed out after {self.config.openroad_timeout}s") from exc
            output = proc.stdout.strip()
            return OpenRoadResult(proc.returncode == 0, output, script, proc.returncode)
