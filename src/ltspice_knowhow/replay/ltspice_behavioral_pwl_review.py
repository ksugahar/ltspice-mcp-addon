"""Behavioral-source and PWL replay checks."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .ltspice_startup_device_review import validate_ltspice_v60_run


BEHAVIORAL="behavioralsource_expression_dependency_unit_waveform_netlist_owner_identity"
PWL="pwl_breakpoint_interpolation_timestep_waveform_run_owner_identity"


def _number(value:object,*,positive:bool=False)->bool:return isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(float(value)) and (not positive or float(value)>0.0)
def _vector(value:object)->list[float]:
    if not isinstance(value,list) or not value or not all(_number(item) for item in value):return []
    return [float(item) for item in value]
def _close(left:object,right:object)->bool:return _number(left) and _number(right) and math.isclose(float(left),float(right),rel_tol=1e-9,abs_tol=1e-12)
def _generation(row:Mapping[str,object],*fields:str)->bool:
    generation=str(row.get("generation_id") or "");return bool(generation) and all(row.get(field)==generation for field in fields)
def _digest(value:object)->bool:
    text=str(value or "").lower();return len(text)==64 and all(c in "0123456789abcdef" for c in text)


def _behavioral_ok(row:Mapping[str,object])->bool:
    voltage=_vector(row.get("voltage_input_v"));current=_vector(row.get("current_input_a"));output=_vector(row.get("waveform_output_v"));gain=row.get("gain");resistance=row.get("resistance_ohm");dependencies=row.get("dependencies");units=row.get("dependency_units")
    values_ok=len(voltage)>0 and len(voltage)==len(current)==len(output) and _number(gain) and _number(resistance,positive=True);expected=[v*float(gain)+i*float(resistance) for v,i in zip(voltage,current)] if values_ok else []
    fields=("expression","dependencies","dependency_units","output_unit","voltage_input_v","current_input_a","gain","resistance_ohm","waveform_output_v","netlist_revision_sha256","netlist_owner")
    return (_generation(row,"expression_generation_id","dependency_generation_id","unit_generation_id","waveform_generation_id","netlist_generation_id","owner_generation_id","result_generation_id") and row.get("expression")=="V(in)*gain + I(Rsense)*resistance" and dependencies==["V(in)","I(Rsense)","gain","resistance"] and isinstance(units,Mapping) and dict(units)=={"V(in)":"V","I(Rsense)":"A","gain":"1","resistance":"ohm"} and row.get("output_unit")=="V" and all(_close(a,b) for a,b in zip(output,expected)) and all(row.get("replayed_"+field)==row.get(field) for field in fields) and _digest(row.get("netlist_revision_sha256")) and str(row.get("netlist_owner") or "").startswith("ltspice/netlist:") and _digest(row.get("result_sha256")) and row.get("replayed_result_sha256")==row.get("result_sha256"))


def _linear(times:list[float],values:list[float],point:float)->float|None:
    if point<times[0] or point>times[-1]:return None
    for index in range(len(times)-1):
        if times[index]<=point<=times[index+1]:
            fraction=(point-times[index])/(times[index+1]-times[index]);return values[index]+fraction*(values[index+1]-values[index])
    return values[-1]


def _pwl_ok(row:Mapping[str,object])->bool:
    breaks=_vector(row.get("breakpoint_time_s"));break_values=_vector(row.get("breakpoint_value_v"));samples=_vector(row.get("sample_time_s"));sample_values=_vector(row.get("sample_value_v"));step=row.get("maximum_timestep_s")
    valid=len(breaks)>=2 and len(breaks)==len(break_values) and len(samples)==len(sample_values)>0 and all(a<b for a,b in zip(breaks,breaks[1:])) and all(a<b for a,b in zip(samples,samples[1:])) and _number(step,positive=True) and float(step)<=min(b-a for a,b in zip(breaks,breaks[1:]))
    expected=[_linear(breaks,break_values,time) for time in samples] if valid else [];fields=("breakpoint_time_s","breakpoint_value_v","interpolation","sample_time_s","sample_value_v","maximum_timestep_s","waveform_revision_sha256","run_id","run_owner")
    return (_generation(row,"breakpoint_generation_id","interpolation_generation_id","timestep_generation_id","waveform_generation_id","run_generation_id","owner_generation_id","result_generation_id") and valid and row.get("interpolation")=="linear" and all(any(_close(point,sample) for sample in samples) for point in breaks) and all(value is not None and _close(actual,value) for actual,value in zip(sample_values,expected)) and all(row.get("replayed_"+field)==row.get(field) for field in fields) and _digest(row.get("waveform_revision_sha256")) and str(row.get("run_id") or "").startswith("run:") and str(row.get("run_owner") or "").startswith("ltspice/run:") and _digest(row.get("result_sha256")) and row.get("replayed_result_sha256")==row.get("result_sha256"))


def validate_ltspice_v59_run(run:Mapping[str,object])->bool:
    if not isinstance(run,Mapping):return False
    if not validate_ltspice_v60_run(run):return False
    behavioral=run.get(BEHAVIORAL);pwl=run.get(PWL)
    if behavioral is None and pwl is None:return True
    return isinstance(behavioral,Mapping) and isinstance(pwl,Mapping) and _behavioral_ok(behavioral) and _pwl_ok(pwl)
