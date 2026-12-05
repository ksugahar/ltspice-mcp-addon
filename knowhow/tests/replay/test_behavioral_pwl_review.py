from copy import deepcopy

from ltspice_knowhow.replay.ltspice_behavioral_pwl_review import BEHAVIORAL,PWL,validate_ltspice_v59_run


CASE_IDS={"v59_source_tool_behavioralsource_expression_dependency_unit_waveform_netlist_owner_mismatch","v59_source_tool_pwl_breakpoint_interpolation_timestep_waveform_run_owner_mismatch"}
def _row(name,fields,values,digit):return {"generation_id":name,**{field:name for field in fields},**values,**{"replayed_"+key:value for key,value in values.items()},"result_sha256":digit*64,"replayed_result_sha256":digit*64}
def _run():
    behavioral={"expression":"V(in)*gain + I(Rsense)*resistance","dependencies":["V(in)","I(Rsense)","gain","resistance"],"dependency_units":{"V(in)":"V","I(Rsense)":"A","gain":"1","resistance":"ohm"},"output_unit":"V","voltage_input_v":[0.0,1.0,2.0],"current_input_a":[0.0,0.1,0.2],"gain":2.0,"resistance_ohm":5.0,"waveform_output_v":[0.0,2.5,5.0],"netlist_revision_sha256":"3"*64,"netlist_owner":"ltspice/netlist:test"}
    pwl={"breakpoint_time_s":[0.0,1e-6,2e-6],"breakpoint_value_v":[0.0,1.0,0.0],"interpolation":"linear","sample_time_s":[0.0,0.5e-6,1e-6,1.5e-6,2e-6],"sample_value_v":[0.0,0.5,1.0,0.5,0.0],"maximum_timestep_s":0.5e-6,"waveform_revision_sha256":"5"*64,"run_id":"run:test","run_owner":"ltspice/run:test"}
    return {BEHAVIORAL:_row("behavioral",("expression_generation_id","dependency_generation_id","unit_generation_id","waveform_generation_id","netlist_generation_id","owner_generation_id","result_generation_id"),behavioral,"4"),PWL:_row("pwl",("breakpoint_generation_id","interpolation_generation_id","timestep_generation_id","waveform_generation_id","run_generation_id","owner_generation_id","result_generation_id"),pwl,"6")}
def test_v59_case_ids_are_frozen():assert len(CASE_IDS)==2
def test_v59_positive_identities_are_accepted():assert validate_ltspice_v59_run(_run())
def test_v59_replay_mutations_are_rejected():
    value=deepcopy(_run());value[BEHAVIORAL]["replayed_netlist_owner"]="ltspice/netlist:stale";value[PWL]["replayed_run_owner"]="ltspice/run:stale";assert not validate_ltspice_v59_run(value)
def test_v59_self_consistent_waveform_contradictions_are_rejected():
    value=deepcopy(_run());value[BEHAVIORAL]["waveform_output_v"]=value[BEHAVIORAL]["replayed_waveform_output_v"]=[9.0,9.0,9.0];value[PWL]["interpolation"]=value[PWL]["replayed_interpolation"]="nearest";assert not validate_ltspice_v59_run(value)
