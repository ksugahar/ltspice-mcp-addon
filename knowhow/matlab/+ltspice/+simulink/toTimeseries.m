function out = toTimeseries(result, traces, options)
%TOTIMESERIES Transient traces of an LTspice run as MATLAB timeseries.
%   TS = ltspice.simulink.toTimeseries(RESULT, TRACES) returns one
%   timeseries per trace name (for example "V(out)"), named after the
%   trace, for a From Workspace block or for comparison with Simulink logs.
%   RESULT is an ltspice.run / runWithSignals result or a readRaw struct.
%   Dataset=true returns a Simulink.SimulationData.Dataset instead.
%   Step picks one run of a stepped simulation.
arguments
    result (1,1) struct
    traces (:,1) string
    options.Step (1,1) double {mustBeInteger, mustBePositive} = 1
    options.Dataset (1,1) logical = false
end
data = result;
if isfield(result, "waveform")
    data = result.waveform;
end
if data.analysis ~= "transient"
    error("ltspice:simulink:NotTransient", ...
        "toTimeseries needs a transient run, not %s.", data.analysis);
end
if options.Step > data.step_count
    error("ltspice:simulink:Step", "The run has %d step(s), not %d.", data.step_count, options.Step);
end
rows = data.step_ranges(options.Step, 1):data.step_ranges(options.Step, 2);
time = abs(real(data.values(rows, 1)));
series = timeseries.empty;
for k = 1:numel(traces)
    column = find(strcmpi(data.names, traces(k)), 1);
    if isempty(column)
        error("ltspice:simulink:TraceNotFound", "Trace not found: %s.", traces(k));
    end
    ts = timeseries(real(data.values(rows, column)), time);
    ts.Name = char(traces(k));
    ts.TimeInfo.Units = 'seconds';
    series(k, 1) = ts;
end
if options.Dataset
    out = Simulink.SimulationData.Dataset;
    for k = 1:numel(series)
        out = out.addElement(series(k), char(traces(k)));
    end
else
    out = series;
end
end
