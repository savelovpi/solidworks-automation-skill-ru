"""Automate native wire features, STEP imports and component replacements with an explicit target."""
from __future__ import annotations
import json, math, os, subprocess
from pathlib import Path
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

from scripts import trusted_windows_tools as tools

# @brief Permit the largest valid specification on stdin while bounding local subprocess request size.
MAX_NATIVE_REQUEST_BYTES = 1024 * 1024

class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

class Sweep(Strict):
    name: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z][A-Za-z0-9_]*$')
    control_points_mm: list[tuple[float,float,float]] = Field(min_length=2,max_length=6)
    diameter_mm: float = Field(gt=0,le=100)
    color: tuple[float,float,float] = (.8,.8,.8)
    @model_validator(mode='after')
    def check(self):
        if any(not 0<=v<=1 for v in self.color): raise ValueError('RGB must be within 0..1')
        if any(abs(v)>10000 for p in self.control_points_mm for v in p): raise ValueError('Coordinate exceeds 10 m')
        if math.dist(self.control_points_mm[0],self.control_points_mm[-1])<.001: raise ValueError('Open path required')
        return self

class Box(Strict):
    name: str = Field(min_length=1,max_length=100,pattern=r'^[A-Za-z][A-Za-z0-9_]*$')
    bounds_mm: tuple[float,float,float,float,float,float]
    color: tuple[float,float,float] = (.75,.75,.75)
    @model_validator(mode='after')
    def check(self):
        if any(self.bounds_mm[i+3]<=self.bounds_mm[i] for i in range(3)): raise ValueError('Positive box dimensions required')
        if any(abs(v)>10000 for v in self.bounds_mm): raise ValueError('Coordinate exceeds 10 m')
        if any(not 0<=v<=1 for v in self.color): raise ValueError('RGB must be within 0..1')
        return self

class BuildSpec(Strict):
    sweeps: list[Sweep] = Field(default_factory=list,max_length=64)
    boxes: list[Box] = Field(default_factory=list,max_length=64)
    @model_validator(mode='after')
    def check(self):
        names=[x.name for x in self.sweeps+self.boxes]
        if not names or len(set(names))!=len(names): raise ValueError('Unique feature names required')
        return self

class Target(Strict):
    expected_document_path: str = Field(min_length=1)
    response_format: Literal['json','markdown'] = 'json'

class BuildInput(Target):
    spec_path: str = Field(min_length=1)
    dry_run: bool = True

class ImportInput(Target):
    step_path: str = Field(min_length=1)
    output_path: str = Field(min_length=1)

class ReplaceInput(Target):
    component_name: str = Field(min_length=1)
    replacement_path: str = Field(min_length=1)
    configuration: str = ''

class DeleteInput(Target):
    body_names: list[str] = Field(min_length=1,max_length=256)
    feature_name: str = Field(default='ReviewedBodyExclusion',pattern=r'^[A-Za-z][A-Za-z0-9_]*$')


def _interop_root(process_id: int) -> Path:
    """Load both interop assemblies from the running host's installation only."""
    from scripts.sw_api_lookup import _process_executable

    install = tools.trusted_file(_process_executable(process_id)).parent
    for root in (install / "api" / "redist", install):
        try:
            tools.trusted_file(root / "SolidWorks.Interop.sldworks.dll")
            tools.trusted_file(root / "SolidWorks.Interop.swconst.dll")
        except FileNotFoundError:
            continue
        return root
    raise FileNotFoundError("The running SOLIDWORKS installation lacks the required interop assemblies.")


def _run_bridge(request: str, process_id: int, *, timeout: int = 240) -> subprocess.CompletedProcess:
    """Run the bundled bridge once under the Windows PowerShell execution policy."""
    if len(request.encode("utf-8")) > MAX_NATIVE_REQUEST_BYTES:
        raise ValueError("Native request exceeds 1 MiB")
    try:
        powershell = tools.windows_powershell()
        bridge = tools.trusted_file(Path(__file__).with_suffix(".ps1"))
        tools.trusted_file(bridge.with_suffix(".cs"))
        interop = _interop_root(process_id)
        return subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-File", str(bridge), "-InteropRoot", str(interop)],
            cwd=str(powershell.parent), env=tools.tool_environment(powershell), shell=False,
            input=request, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        raise RuntimeError(f"Cannot launch the native bridge with trusted local files: {exc}") from exc


def invoke_native(sw, target, action, **values):
    """Use fixed operations under the MCP host lock. Do not accept scripts or method names."""
    from scripts.sw_connect import get_com_member as get
    expected=Path(target)
    if not expected.is_absolute(): raise ValueError('Absolute document path required')
    model=get(sw,'ActiveDoc')
    if model is None or os.path.normcase(os.path.abspath(get(model,'GetPathName')))!=os.path.normcase(os.path.abspath(str(expected))):
        raise ValueError('Active document target mismatch')
    if action in {"build", "exclude", "replace"} and not values.get("dry_run"):
        if get(model, "IsOpenedReadOnly") != 0:
            raise ValueError("Cannot modify a read-only document.")
    process_id = int(get(sw, "GetProcessID"))
    payload = dict(process_id=process_id, source=str(expected), action=action, **values)
    request = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    proc = _run_bridge(request, process_id)
    if proc.returncode:
        reason = proc.stderr.strip() or proc.stdout.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"Windows PowerShell blocked or failed to run the native bridge: {reason}")
    return json.loads(proc.stdout.lstrip('\ufeff'))


def _unverified_host_payload(sw):
    """Block known host years outside the validated range. An unknown revision remains inconclusive."""
    try:
        from scripts.sw_connect import get_sw_version
        from scripts.capabilities import load_capabilities, verified_years
        info = get_sw_version(sw)
        years = sorted(verified_years(load_capabilities().get("verified_versions", {}).get("solidworks", [])))
    except Exception:
        return None
    year = info.get("year")
    if year is None or not years or int(year) in years:
        return None
    return {
        "status": "blocked",
        "error_code": "SW_HOST_VERSION_UNVERIFIED",
        "capability_id": "native_round_sweeps",
        "host_version": int(year),
        "host_revision": info.get("revision"),
        "verified_versions": years,
        "retryable": False,
        "manual_review_required": True,
        "message": (
            f"Native wire operations depend on a version-specific PIA. SOLIDWORKS {int(year)} "
            f"(revision {info.get('revision')}) falls outside the verified years {years}. "
            "Execution blocked. Retest on a verified release or review manually."
        ),
    }


def register_tools(mcp, connect, run_locked, response_enum):
    """Bind the fixed operation set to the current process and the host lock."""
    def run(params,action,**values):
        def op():
            sw,_=connect(wait_seconds=1)
            blocked=_unverified_host_payload(sw)
            if blocked:
                return blocked
            return invoke_native(sw,params.expected_document_path,action,**values)
        return run_locked(op,response_enum(params.response_format))

    @mcp.tool(name='solidworks_inspect_native_geometry',title='Inspect native geometry',annotations={'openWorldHint':False,'readOnlyHint':True,'destructiveHint':False})
    def inspect(params:Target)->str:
        """Read body names, bounding boxes, volume, feature errors and component transforms without saving."""
        return run(params,'inspect')

    @mcp.tool(name='solidworks_build_round_sweeps',title='Build round sweeps',annotations={'openWorldHint':False,'readOnlyHint':False,'destructiveHint':False})
    def build(params:BuildInput)->str:
        """Build round sweeps on equation curves and rectangular extrusions from a validated specification. Leaves the document unsaved."""
        path=Path(params.spec_path)
        if not path.is_absolute(): raise ValueError('Absolute spec path required')
        spec=BuildSpec.model_validate_json(path.read_text(encoding='utf-8-sig'))
        return run(params,'build',dry_run=params.dry_run,spec=spec.model_dump())

    @mcp.tool(name='solidworks_import_step_part',title='Import STEP part',annotations={'openWorldHint':False,'readOnlyHint':False,'destructiveHint':False})
    def import_step(params:ImportInput)->str:
        """Import STEP as a new multibody part and restore import options. Requires a new SLDPRT path."""
        src,dst=Path(params.step_path),Path(params.output_path)
        if not src.is_absolute() or not src.is_file() or src.suffix.lower() not in {'.step','.stp'}: raise ValueError('Existing absolute STEP path required')
        if not dst.is_absolute() or dst.exists() or dst.suffix.lower()!='.sldprt' or not dst.parent.is_dir(): raise ValueError('New absolute SLDPRT path in existing directory required')
        return run(params,'import',step_path=str(src),output_path=str(dst))

    @mcp.tool(name='solidworks_replace_component_preserving_transform',title='Replace component preserving transform',annotations={'openWorldHint':False,'readOnlyHint':False,'destructiveHint':True})
    def replace(params:ReplaceInput)->str:
        """Replace one fixed occurrence by its exact instance name. Verify transforms and other occurrences. Leaves the document unsaved."""
        path=Path(params.replacement_path)
        if not path.is_absolute() or not path.is_file() or path.suffix.lower() not in {'.sldprt','.sldasm'}: raise ValueError('Existing absolute native component required')
        return run(params,'replace',component_name=params.component_name,replacement_path=str(path),configuration=params.configuration)

    @mcp.tool(name='solidworks_exclude_reviewed_bodies',title='Exclude reviewed bodies',annotations={'openWorldHint':False,'readOnlyHint':False,'destructiveHint':True})
    def exclude(params:DeleteInput)->str:
        """Add a native Delete Body feature for the listed bodies. Preserve editable history and leave the document unsaved."""
        if len(set(params.body_names))!=len(params.body_names): raise ValueError('Duplicate body name')
        return run(params,'exclude',body_names=params.body_names,feature_name=params.feature_name)
