function result = runInterval(netlistFile, inputNames, inputValues, state, options)
%RUNINTERVAL Advance an LTspice circuit by one sample with held inputs.
%   RESULT = ltspice.simulink.runInterval(FILE, NAMES, VALUES, STATE,
%   Duration_s=D) starts the circuit from STATE (node voltages and inductor
%   currents, see ltspice.extractTransientState), holds each input NAMES(k)
%   at VALUES(k) for D seconds through its ${NAMES(k)_PWL} source, and
%   returns the run and the state at the end. The first call takes
%   ltspice.simulink.emptyState().
arguments
    netlistFile (1,1) string {mustBeFile}
    inputNames (:,1) string
    inputValues (:,1) double
    state (1,1) struct
    options.Duration_s (1,1) double {mustBePositive}
    options.OutputDirectory (1,1) string
    options.MaxStep_s (1,1) double {mustBePositive} = inf
    options.Timeout_s (1,1) double {mustBePositive} = 300
    options.Executable (1,1) string = ""
end
if numel(inputNames) ~= numel(inputValues)
    error("ltspice:simulink:InputCount", "Input name and value counts differ.");
end
if ~isfolder(options.OutputDirectory)
    mkdir(options.OutputDirectory);
end
[~, stem, extension] = fileparts(netlistFile);
stateNetlist = fullfile(options.OutputDirectory, stem + "_interval" + extension);
ltspice.applyTransientState(netlistFile, state, stateNetlist, ...
    Duration_s=options.Duration_s, MaxStep_s=options.MaxStep_s);
signals = struct();
for k = 1:numel(inputNames)
    if ~isvarname(inputNames(k))
        error("ltspice:simulink:InputName", ...
            "Input names must be valid MATLAB names: %s.", inputNames(k));
    end
    signals.(inputNames(k)) = [0, inputValues(k); options.Duration_s, inputValues(k)];
end
simulation = ltspice.simulink.runWithSignals(stateNetlist, InputSignals=signals, ...
    Executable=options.Executable, OutputDirectory=options.OutputDirectory, ...
    Timeout_s=options.Timeout_s, DependenciesFrom=netlistFile);
nextState = ltspice.extractTransientState(simulation, NetlistFile=simulation.run_netlist);
nextState.time_s = state.time_s + options.Duration_s;
result = struct("schema", "ltspice_knowhow.simulink.interval.v1", ...
    "simulation", simulation, "state", nextState, "duration_s", options.Duration_s, ...
    "input_names", inputNames, "input_values", inputValues);
end
