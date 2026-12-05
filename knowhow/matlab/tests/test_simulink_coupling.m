function tests = test_simulink_coupling
% LTspice - Simulink coupling (ltspice.simulink). T1 needs neither LTspice
% nor Simulink; the others are skipped when either is missing. The pass
% criteria were fixed before the first run.
tests = functiontests(localfunctions);
end

function setupOnce(t)
t.TestData.OldPath = path;
t.TestData.Matlab = fileparts(fileparts(mfilename('fullpath')));
addpath(t.TestData.Matlab);
t.TestData.Fixtures = fullfile(t.TestData.Matlab, "tests", "fixtures");
root = getenv("LTSPICE_TEST_TEMP");
if isempty(root)
    root = tempdir;
end
t.TestData.Root = string(tempname(root));
mkdir(t.TestData.Root);
t.TestData.Live = ltspice.LTspice.isAvailable() && license('test', 'Simulink') == 1;
end

function teardownOnce(t)
path(t.TestData.OldPath);
if isfolder(t.TestData.Root)
    rmdir(t.TestData.Root, 's');
end
end

function requireLive(t)
t.assumeTrue(t.TestData.Live, "LTspice or Simulink is not available on this host.");
end

% T1: the step-folder ring keeps only the most recent folders.
function testT1StepFolderRing(t)
root = fullfile(t.TestData.Root, "ring");
mkdir(root);
kept = strings(0, 1);
for k = 1:7
    folder = fullfile(root, sprintf("step_%06d", k));
    mkdir(folder);
    kept(end + 1, 1) = string(folder); %#ok<AGROW>
    kept = ltspice.simulink.internal.runArtifacts("prune", kept, 3);
    verifyLessThanOrEqual(t, numel(kept), 3);
end
remaining = string({dir(fullfile(root, 'step_*')).name}');
verifyEqual(t, sort(remaining), ["step_000005"; "step_000006"; "step_000007"]);
end

function testSignalPlaceholdersMustMatch(t)
deck = writeDeck(t, "placeholders.cir", rcDeck("drive", 1e-3));
verifyError(t, @() ltspice.simulink.runWithSignals(deck, InputSignals=struct()), ...
    "ltspice:simulink:SignalMissing");
signals = struct("drive", [0 1; 1e-3 1], "extra", [0 1; 1e-3 1]);
verifyError(t, @() ltspice.simulink.runWithSignals(deck, InputSignals=signals), ...
    "ltspice:simulink:SignalUnused");
end

% T2: open loop, a timeseries step into an RC low-pass, against 1-exp(-t/RC).
function testT2OpenLoopStepResponse(t)
requireLive(t);
deck = writeDeck(t, "rc_open.cir", rcDeck("drive", 5e-3));
edge = 1e-9;
step = timeseries([0; 0; 1; 1], [0; 1e-3; 1e-3 + edge; 5e-3]);
r = ltspice.simulink.runWithSignals(deck, InputSignals=struct("drive", step), ...
    OutputDirectory=fullfile(t.TestData.Root, "t2"));
out = ltspice.simulink.toTimeseries(r, "V(out)");
verifyClass(t, out, "timeseries");
times = linspace(1.5e-3, 5e-3, 10)';
[time, index] = unique(out.Time);
measured = interp1(time, out.Data(index), times);
expected = 1 - exp(-(times - 1e-3 - edge / 2) / 1e-3);
verifyLessThanOrEqual(t, max(abs(measured - expected)), 2e-3);
data = ltspice.simulink.toTimeseries(r, ["V(in)"; "V(out)"], Dataset=true);
verifyEqual(t, data.numElements, 2);
end

% T3: the sampled block against one continuous run with the same held inputs.
function testT3BlockMatchesContinuousRun(t)
requireLive(t);
fixture = fullfile(t.TestData.Fixtures, "ltspice_multi_io.cir");
model = "ltspice_t3_block";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
started = tic;
y = runConstantModel(t, model, fixture, fullfile(t.TestData.Root, "t3"), 0.004);
elapsed = toc(started);
verifySize(t, y, [5, 2]);

reference = fullfile(t.TestData.Root, "t3_reference");
deck = fullfile(reference, "multi_io_continuous.cir");
ltspice.applyTransientState(fixture, ltspice.simulink.emptyState(), deck, ...
    Duration_s=5e-3, MaxStep_s=1e-5);
r = ltspice.simulink.runWithSignals(deck, OutputDirectory=reference, ...
    InputSignals=struct("drive1", [0 1; 5e-3 1], "drive2", [0 2; 5e-3 2]), ...
    DependenciesFrom=fixture);
ts = ltspice.simulink.toTimeseries(r, ["V(out1)"; "V(out2)"]);
instants = (1:5)' * 1e-3;
expected = [sampleAt(ts(1), instants), sampleAt(ts(2), instants)];
limit = 3e-4 * (1:5)' + 1e-4;
relative = abs(y - expected) ./ abs(expected);
t.log(1, sprintf("T3 relative errors: %s", mat2str(relative, 3)));
verifyLessThanOrEqual(t, relative, [limit, limit]);
% T6: cost, recorded only.
t.log(1, sprintf("T6 seconds per block step: %.3f (5 steps, %.2f s in all)", elapsed / 5, elapsed));
end

% T4: a closed loop through the block against the rerun-from-zero reference.
function testT4ClosedLoopMatchesReference(t)
requireLive(t);
deck = writeDeck(t, "rc_loop.cir", rcDeck("control", 1e-3));
K = 2;
reference = ltspice.simulink.runClosedLoop(deck, @(~, y, ~) K * (1 - y), ...
    SampleTime_s=1e-3, Steps=10, InputName="control", OutputTrace="V(out)", ...
    MaxStep_s=1e-5, OutputDirectory=fullfile(t.TestData.Root, "t4_reference"));

model = "ltspice_t4_loop";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
new_system(model);
add_block("simulink/Sources/Constant", model + "/Reference", Value="1");
add_block("simulink/Math Operations/Sum", model + "/Error", Inputs="+-");
add_block("simulink/Math Operations/Gain", model + "/Controller", Gain=string(K));
ltspice.simulink.buildBlock(model, Netlist=deck, InputNames="control", ...
    OutputTraces="V(out)", SampleTime_s=1e-3, MaxStep_s=1e-5, Timeout_s=60, ...
    RootDirectory=fullfile(t.TestData.Root, "t4"));
add_block("simulink/Discrete/Unit Delay", model + "/Delay", SampleTime="1e-3");
add_block("simulink/Sinks/To Workspace", model + "/Log", VariableName="y", SaveFormat="Array");
add_line(model, "Reference/1", "Error/1");
add_line(model, "Error/1", "Controller/1");
add_line(model, "Controller/1", "LTspice Circuit/1");
add_line(model, "LTspice Circuit/1", "Delay/1");
add_line(model, "Delay/1", "Error/2");
add_line(model, "LTspice Circuit/1", "Log/1");
set_param(model, StopTime="0.009", Solver="FixedStepDiscrete", FixedStep="1e-3");
out = sim(model);
y = out.y(:);
verifySize(t, y, [10, 1]);
limit = 3e-4 * (1:10)' + 1e-4;
relative = abs(y - reference.output) ./ abs(reference.output);
t.log(1, sprintf("T4 relative errors: %s", mat2str(relative, 3)));
verifyLessThanOrEqual(t, relative, limit);
end

% T5: failures reach Simulink and keep their evidence; good runs leave none.
function testT5FailureKeepsEvidence(t)
requireLive(t);
fixture = fullfile(t.TestData.Fixtures, "ltspice_multi_io.cir");
root = fullfile(t.TestData.Root, "t5_failed");
model = "ltspice_t5_failed";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
new_system(model);
add_block("simulink/Sources/Constant", model + "/Input", Value="[1;2]");
ltspice.simulink.buildBlock(model, Netlist=fixture, InputNames=["drive1"; "drive2"], ...
    OutputTraces="V(missing)", SampleTime_s=1e-3, RootDirectory=root);
add_line(model, "Input/1", "LTspice Circuit/1");
set_param(model, StopTime="0", Solver="FixedStepDiscrete", FixedStep="1e-3");
verifyError(t, @() sim(model), "Simulink:blocks:MSFB_BlockMethodFailed");
logs = dir(fullfile(root, '*.log'));
verifySize(t, logs, [1, 1]);
text = string(fileread(fullfile(logs.folder, logs.name)));
verifyTrue(t, contains(text, "schema=ltspice_knowhow.simulink.block_run.v1"));
verifyTrue(t, contains(text, "FAILED"));
verifyTrue(t, contains(text, "finished failed=1"));
verifyNotEmpty(t, dir(fullfile(root, 'tp*')));
end

function testT5GoodRunsRepeatAndLeaveNoSteps(t)
requireLive(t);
fixture = fullfile(t.TestData.Fixtures, "ltspice_multi_io.cir");
root = fullfile(t.TestData.Root, "t5_good");
model = "ltspice_t5_good";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
first = runConstantModel(t, model, fixture, root, 0.002);
second = sim(model).y;
verifyEqual(t, second, first, "AbsTol", 1e-12);
verifyEmpty(t, dir(fullfile(root, 'tp*')));
logs = dir(fullfile(root, '*.log'));
lines = splitlines(strtrim(string(fileread(fullfile(logs.folder, logs.name)))));
verifyEqual(t, nnz(startsWith(lines, "step=")), 3);
verifyTrue(t, contains(lines(end), "finished failed=0"));
end

% Helpers

function y = runConstantModel(t, model, fixture, root, stopTime)
new_system(model);
add_block("simulink/Sources/Constant", model + "/Inputs", Value="[1;2]");
ltspice.simulink.buildBlock(model, Netlist=fixture, InputNames=["drive1"; "drive2"], ...
    OutputTraces=["V(out1)"; "V(out2)"], SampleTime_s=1e-3, MaxStep_s=1e-5, ...
    Timeout_s=60, RootDirectory=root);
add_block("simulink/Sinks/To Workspace", model + "/Log", VariableName="y", SaveFormat="Array");
add_line(model, "Inputs/1", "LTspice Circuit/1");
add_line(model, "LTspice Circuit/1", "Log/1");
set_param(model, StopTime=string(stopTime), Solver="FixedStepDiscrete", FixedStep="1e-3");
out = sim(model);
y = out.y;
verifyClass(t, y, "double");
end

function value = sampleAt(ts, instants)
[time, index] = unique(ts.Time);
value = interp1(time, ts.Data(index), instants);
end

function text = rcDeck(inputName, stopTime)
text = ["* RC low-pass driven from MATLAB", ...
    "V1 in 0 PWL FILE=""${" + inputName + "_PWL}""", ...
    "R1 in out 1k", "C1 out 0 1u", ...
    sprintf(".tran 0 %g 0 5u", stopTime), ".save V(in) V(out)", ".end"];
end

function file = writeDeck(t, name, lines)
file = fullfile(t.TestData.Root, name);
handle = fopen(file, 'w');
cleanup = onCleanup(@() fclose(handle));
fprintf(handle, '%s\n', lines);
clear cleanup
end

function closeModel(name)
if bdIsLoaded(name)
    close_system(name, 0);
end
end
