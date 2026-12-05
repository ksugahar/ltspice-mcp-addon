function sfunction(block)
%SFUNCTION Level-2 MATLAB S-function: an LTspice circuit as a sampled block.
%   Use it through the top-level wrapper ltspice_sfun (Simulink needs a
%   function on the path) and build the block with
%   ltspice.simulink.buildBlock. At each sample the block holds its inputs
%   for one sample time, advances the circuit by one LTspice run from the
%   state the previous sample left (ltspice.simulink.runInterval), and
%   outputs the traces at the end of that sample. The input feeds the
%   output directly, so a feedback loop needs a Unit Delay.
%
%   Dialog parameters: 1 netlist (.cir/.net/.sp or an .asc schematic; a
%   relative path is taken from the model file's folder), 2 input names,
%   3 output traces, 4 sample time [s], 5 artifact root folder ("" puts
%   it under tempdir), 6 maximum LTspice step [s], 7 timeout per run [s],
%   8 LTspice executable ("" finds it). The library block made by
%   ltspice.simulink.makeLibrary sets them from its mask.
%
%   Each run writes one log FOLDER/<block path>.log. The last three step
%   folders are kept while the run goes on; a run that ends well removes
%   them, a failed run keeps them.
setup(block);
end

function setup(b)
b.NumDialogPrms = 8;
b.NumInputPorts = 1;
b.NumOutputPorts = 1;
b.SetPreCompInpPortInfoToDynamic;
b.SetPreCompOutPortInfoToDynamic;
b.InputPort(1).Dimensions = numel(names(b.DialogPrm(2).Data));
b.InputPort(1).DirectFeedthrough = true;
b.OutputPort(1).Dimensions = numel(names(b.DialogPrm(3).Data));
b.SampleTimes = [b.DialogPrm(4).Data 0];
b.SimStateCompliance = 'CustomSimState';
b.RegBlockMethod('PostPropagationSetup', @postSetup);
b.RegBlockMethod('Start', @start);
b.RegBlockMethod('Outputs', @outputs);
b.RegBlockMethod('Update', @update);
b.RegBlockMethod('GetSimState', @getSimState);
b.RegBlockMethod('SetSimState', @setSimState);
b.RegBlockMethod('Terminate', @terminate);
end

function postSetup(b)
b.NumDworks = 1;
b.Dwork(1).Name = 'step';
b.Dwork(1).Dimensions = 1;
b.Dwork(1).DatatypeID = 0;
b.Dwork(1).Complexity = 'Real';
b.Dwork(1).UsedAsDiscState = true;
end

function start(b)
b.Dwork(1).Data = 0;
root = string(b.DialogPrm(5).Data);
if strlength(root) == 0
    root = fullfile(tempdir, "ltspice_simulink");
end
if ~isfolder(root)
    mkdir(root);
end
logPath = ltspice.simulink.internal.runArtifacts("logpath", root, b.BlockHandle);
entry = struct("state", ltspice.simulink.emptyState(), "pending_state", [], ...
    "pending_output", [], "has_pending", false, "folder", string(tempname(root)), ...
    "log_path", logPath, "kept", strings(0, 1), "keep_count", 3, "failed", false, ...
    "netlist", "");
mkdir(entry.folder);
entry.netlist = netlistOf(b, entry.folder);
ltspice.simulink.internal.runArtifacts("begin", logPath, sprintf( ...
    'schema=ltspice_knowhow.simulink.block_run.v1 block=%s netlist=%s sample_time_s=%.17g started=%s artifacts=%s kept_steps=%d', ...
    getfullname(b.BlockHandle), entry.netlist, b.DialogPrm(4).Data, ...
    string(datetime("now", "TimeZone", "local"), "yyyy-MM-dd'T'HH:mm:ssXXX"), ...
    entry.folder, entry.keep_count));
storage("set", key(b), entry);
end

function outputs(b)
k = b.Dwork(1).Data + 1;
entry = storage("get", key(b));
if entry.has_pending
    b.OutputPort(1).Data = entry.pending_output;
    return
end
inputNames = names(b.DialogPrm(2).Data);
traces = names(b.DialogPrm(3).Data);
stepFolder = fullfile(entry.folder, sprintf("step_%06d", k));
u = b.InputPort(1).Data(:);
try
    started = tic;
    r = ltspice.simulink.runInterval(entry.netlist, inputNames, u, entry.state, ...
        Duration_s=b.DialogPrm(4).Data, OutputDirectory=stepFolder, ...
        MaxStep_s=b.DialogPrm(6).Data, Timeout_s=b.DialogPrm(7).Data, ...
        Executable=string(b.DialogPrm(8).Data));
    y = zeros(numel(traces), 1);
    waveform = r.simulation.waveform;
    for n = 1:numel(traces)
        column = find(strcmpi(waveform.names, traces(n)), 1);
        if isempty(column)
            error("ltspice:simulink:TraceNotFound", "Trace not found: %s.", traces(n));
        end
        y(n) = real(waveform.values(end, column));
    end
    b.OutputPort(1).Data = y;
    entry.pending_state = r.state;
    entry.pending_output = y;
    entry.has_pending = true;
    entry.kept(end + 1, 1) = string(stepFolder);
    storage("set", key(b), entry);
    ltspice.simulink.internal.runArtifacts("append", entry.log_path, sprintf( ...
        'step=%d t=%.17g inputs=[%s] outputs=[%s] elapsed_s=%.3f artifacts=%s', k, b.CurrentTime, ...
        join(compose("%.17g", u.'), ","), join(compose("%.17g", y.'), ","), toc(started), stepFolder));
catch cause
    entry.failed = true;
    storage("set", key(b), entry);
    ltspice.simulink.internal.runArtifacts("append", entry.log_path, sprintf( ...
        'step=%d t=%.17g FAILED identifier=%s message=%s', k, b.CurrentTime, ...
        cause.identifier, cause.message));
    error("ltspice:simulink:StepFailed", ...
        "LTspice step %d at Simulink time %.17g failed: %s", k, b.CurrentTime, cause.message);
end
end

function update(b)
entry = storage("get", key(b));
if ~entry.has_pending
    return
end
entry.state = entry.pending_state;
entry.pending_state = [];
entry.pending_output = [];
entry.has_pending = false;
entry.kept = ltspice.simulink.internal.runArtifacts("prune", entry.kept, entry.keep_count);
storage("set", key(b), entry);
b.Dwork(1).Data = b.Dwork(1).Data + 1;
end

function state = getSimState(b)
state = struct("step", b.Dwork(1).Data, "entry", storage("get", key(b)));
end

function setSimState(b, state)
if ~isstruct(state) || ~all(isfield(state, ["step", "entry"]))
    error("ltspice:simulink:SimState", "Invalid LTspice block SimState.");
end
b.Dwork(1).Data = state.step;
entry = state.entry;
if ~isfolder(entry.folder)
    mkdir(entry.folder);
end
if ~isfile(entry.netlist)
    entry.netlist = netlistOf(b, entry.folder);  % a converted schematic went with its run
end
storage("set", key(b), entry);
end

function terminate(b)
k = key(b);
folder = "";
failed = false;
logPath = "";
try
    entry = storage("get", k);
    folder = entry.folder;
    failed = entry.failed;
    logPath = entry.log_path;
catch
end
storage("remove", k);
if strlength(logPath) > 0
    ltspice.simulink.internal.runArtifacts("append", logPath, ...
        sprintf('finished failed=%d artifacts_retained=%d', failed, failed));
end
ltspice.simulink.internal.runArtifacts("finish", folder, failed);
end

function netlist = netlistOf(b, folder)
model = bdroot(b.BlockHandle);
base = string(fileparts(get_param(model, 'FileName')));
netlist = ltspice.simulink.internal.resolveNetlist(string(b.DialogPrm(1).Data), base, folder, ...
    Executable=string(b.DialogPrm(8).Data));
end

function answer = names(value)
answer = string(value(:));
answer = answer(strlength(answer) > 0);
if isempty(answer)
    error("ltspice:simulink:Names", "At least one name is required.");
end
end

function answer = key(b)
answer = sprintf('%.0f', b.BlockHandle);
end

function value = storage(action, k, value)
persistent entries
if isempty(entries)
    entries = containers.Map('KeyType', 'char', 'ValueType', 'any');
end
switch action
    case "set"
        entries(k) = value;
    case "get"
        if ~isKey(entries, k)
            error("ltspice:simulink:State", "Block state was not initialized.");
        end
        value = entries(k);
    case "remove"
        if isKey(entries, k)
            remove(entries, k);
        end
        value = [];
end
end
