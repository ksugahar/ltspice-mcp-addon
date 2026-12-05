function result = runClosedLoop(netlistFile, controller, options)
%RUNCLOSEDLOOP Sampled feedback around LTspice, rerun from t = 0 each sample.
%   RESULT = ltspice.simulink.runClosedLoop(FILE, CONTROLLER,
%   SampleTime_s=T, Steps=N, InputName="control", OutputTrace="V(out)")
%   computes, for k = 1..N,
%
%       u(k) = CONTROLLER(t(k), y_prev, u_prev)    t(k) = (k-1)*T
%       y(k) = OutputTrace at t(k) + T, with u held over each sample
%
%   where y_prev = y(k-1) (InitialOutput for k = 1) and u_prev = u(k-1)
%   (0 for k = 1). Each sample reruns the circuit from t = 0 with all the
%   held inputs so far, starting from zero state (uic) as the block does,
%   so no state is handed over: it costs N runs of growing length but is
%   the reference the sampled block (ltspice.simulink.sfunction followed by
%   a Unit Delay in the feedback path) should reproduce.
arguments
    netlistFile (1,1) string {mustBeFile}
    controller (1,1) function_handle
    options.SampleTime_s (1,1) double {mustBePositive}
    options.Steps (1,1) double {mustBeInteger, mustBePositive}
    options.InputName (1,1) string = "control"
    options.OutputTrace (1,1) string
    options.InitialOutput (1,1) double = 0
    options.MaxStep_s (1,1) double {mustBePositive} = inf
    options.Timeout_s (1,1) double {mustBePositive} = 300
    options.Executable (1,1) string = ""
    options.OutputDirectory (1,1) string = string(tempname(tempdir))
end
T = options.SampleTime_s;
N = options.Steps;
t = (0:N-1)' * T;
u = zeros(N, 1);
y = zeros(N, 1);
yPrevious = options.InitialOutput;
uPrevious = 0;
edge = T * 1e-9;
[~, stem, extension] = fileparts(netlistFile);
for k = 1:N
    u(k) = controller(t(k), yPrevious, uPrevious);
    % Held input as a staircase: u(j) from t(j) to t(j+1).
    time = zeros(2 * k, 1);
    value = zeros(2 * k, 1);
    for j = 1:k
        time(2*j-1) = t(j) + (j > 1) * edge;
        time(2*j) = t(j) + T;
        value(2*j-1:2*j) = u(j);
    end
    folder = fullfile(options.OutputDirectory, sprintf("step_%06d", k));
    stateNetlist = fullfile(folder, stem + "_closed_loop" + extension);
    ltspice.applyTransientState(netlistFile, ltspice.simulink.emptyState(), stateNetlist, ...
        Duration_s=k * T, MaxStep_s=options.MaxStep_s);
    signals = struct();
    signals.(options.InputName) = [time, value];
    r = ltspice.simulink.runWithSignals(stateNetlist, InputSignals=signals, ...
        Executable=options.Executable, OutputDirectory=folder, ...
        Timeout_s=options.Timeout_s, DependenciesFrom=netlistFile);
    column = find(strcmpi(r.waveform.names, options.OutputTrace), 1);
    if isempty(column)
        error("ltspice:simulink:TraceNotFound", "Trace not found: %s.", options.OutputTrace);
    end
    y(k) = real(r.waveform.values(end, column));
    yPrevious = y(k);
    uPrevious = u(k);
end
result = struct("schema", "ltspice_knowhow.simulink.closed_loop.v1", ...
    "time_s", t, "input", u, "output", y, "output_time_s", t + T, ...
    "output_directory", options.OutputDirectory);
end
