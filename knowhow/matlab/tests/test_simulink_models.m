function tests = test_simulink_models
% Library block, example model, two blocks, SimState, From Workspace and
% .asc input of ltspice.simulink. Needs LTspice and Simulink; skipped
% otherwise. The pass criteria were fixed before the first run.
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
t.assumeTrue(ltspice.LTspice.isAvailable() && license('test', 'Simulink') == 1, ...
    "LTspice or Simulink is not available on this host.");
t.TestData.Library = fullfile(t.TestData.Root, "library");
ltspice.simulink.makeLibrary(t.TestData.Library);
addpath(t.TestData.Library);
load_system(fullfile(t.TestData.Library, "ltspice_lib.slx"));
end

function teardownOnce(t)
bdclose("all");
path(t.TestData.OldPath);
if isfolder(t.TestData.Root)
    rmdir(t.TestData.Root, 's');
end
end

% M1: the library block gives what the buildBlock block gives.
function testM1LibraryBlockEqualsBuiltBlock(t)
fixture = fullfile(t.TestData.Fixtures, "ltspice_multi_io.cir");
model = "m1_library";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
new_system(model);
add_block("simulink/Sources/Constant", model + "/Inputs", Value="[1;2]");
add_block("ltspice_lib/LTspiceCircuit", model + "/LTspice Circuit");
set_param(model + "/LTspice Circuit", netlist=quoted(fixture), ...
    inputNames="{'drive1','drive2'}", outputTraces="{'V(out1)','V(out2)'}", ...
    sampleTime="1e-3", maxStep="1e-5", timeout="60", ...
    artifactFolder=quoted(fullfile(t.TestData.Root, "m1")));
y = finish(model, "Inputs", "LTspice Circuit", 0.002);
reference = builtBlockRun(t, "m1_reference", fixture, ["drive1"; "drive2"], ...
    ["V(out1)"; "V(out2)"], "[1;2]", 0.002);
verifySize(t, y, [3, 2]);
verifyEqual(t, y, reference, "AbsTol", 1e-12);
end

% M2: the example model, moved to another folder, runs and is right.
function testM2ExampleModelMovesAndRuns(t)
built = fullfile(t.TestData.Root, "examples_built");
ltspice.simulink.makeExamples(built);
for name = ["ltspice_lib.slx", "ltspice_rc_control.slx"]
    verifyFalse(t, slxMentions(fullfile(built, name), built), ...
        name + " must not hold the folder it was built in.");
end
bdclose("ltspice_lib");
moved = fullfile(t.TestData.Root, "examples_moved");
copyfile(built, moved);
rmdir(built, 's');
oldPath = addpath(moved);
restore = onCleanup(@() path(oldPath)); %#ok<NASGU>
cleanup = onCleanup(@() closeModel("ltspice_rc_control")); %#ok<NASGU>
load_system(fullfile(moved, "ltspice_rc_control.slx"));
set_param("ltspice_rc_control/RC plant", artifactFolder=quoted(fullfile(t.TestData.Root, "m2")));
out = sim("ltspice_rc_control");
y = out.vout(:);
reference = ltspice.simulink.runClosedLoop(fullfile(moved, "rc_plant.cir"), @(~, v, ~) 2 * (1 - v), ...
    SampleTime_s=1e-3, Steps=10, InputName="control", OutputTrace="V(out)", MaxStep_s=1e-5, ...
    OutputDirectory=fullfile(t.TestData.Root, "m2_reference"));
verifySize(t, y, [10, 1]);
relative = abs(y - reference.output) ./ abs(reference.output);
t.log(1, sprintf("M2 relative errors: %s", mat2str(relative, 3)));
verifyLessThanOrEqual(t, relative, 3e-4 * (1:10)' + 1e-4);
load_system(fullfile(t.TestData.Library, "ltspice_lib.slx"));
end

% M3: two LTspice blocks in one model each give their own single-block result.
function testM3TwoBlocksInOneModel(t)
multi = fullfile(t.TestData.Fixtures, "ltspice_multi_io.cir");
rc = fullfile(t.TestData.Fixtures, "ltspice_pwl_rc_drive.cir");
root = fullfile(t.TestData.Root, "m3");
model = "m3_two_blocks";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
new_system(model);
add_block("simulink/Sources/Constant", model + "/InputsA", Value="[1;2]");
add_block("simulink/Sources/Constant", model + "/InputB", Value="1");
ltspice.simulink.buildBlock(model, Netlist=multi, InputNames=["drive1"; "drive2"], ...
    OutputTraces=["V(out1)"; "V(out2)"], SampleTime_s=1e-3, MaxStep_s=1e-5, ...
    Timeout_s=60, RootDirectory=root, BlockName="A");
ltspice.simulink.buildBlock(model, Netlist=rc, InputNames="drive", OutputTraces="V(out)", ...
    SampleTime_s=1e-3, MaxStep_s=1e-5, Timeout_s=60, RootDirectory=root, BlockName="B");
add_block("simulink/Sinks/To Workspace", model + "/LogA", VariableName="ya", SaveFormat="Array");
add_block("simulink/Sinks/To Workspace", model + "/LogB", VariableName="yb", SaveFormat="Array");
add_line(model, "InputsA/1", "A/1");
add_line(model, "InputB/1", "B/1");
add_line(model, "A/1", "LogA/1");
add_line(model, "B/1", "LogB/1");
set_param(model, StopTime="0.002", Solver="FixedStepDiscrete", FixedStep="1e-3");
out = sim(model);
alone = builtBlockRun(t, "m3_alone_a", multi, ["drive1"; "drive2"], ["V(out1)"; "V(out2)"], "[1;2]", 0.002);
verifyEqual(t, out.ya, alone, "AbsTol", 1e-12);
alone = builtBlockRun(t, "m3_alone_b", rc, "drive", "V(out)", "1", 0.002);
verifyEqual(t, out.yb, alone, "AbsTol", 1e-12);
logs = string({dir(fullfile(root, '*.log')).name});
verifyEqual(t, sort(logs), ["m3_two_blocks_A.log", "m3_two_blocks_B.log"]);
end

% M4: save the operating point after 3 steps, resume for 3 more = 6 steps at once.
function testM4SimStateSaveAndResume(t)
rc = fullfile(t.TestData.Fixtures, "ltspice_pwl_rc_drive.cir");
model = "m4_simstate";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
new_system(model);
add_block("simulink/Sources/Sine Wave", model + "/Drive", SampleTime="1e-3", ...
    Frequency=string(2 * pi * 100));
ltspice.simulink.buildBlock(model, Netlist=rc, InputNames="drive", OutputTraces="V(out)", ...
    SampleTime_s=1e-3, MaxStep_s=1e-5, Timeout_s=60, RootDirectory=fullfile(t.TestData.Root, "m4"));
add_block("simulink/Sinks/To Workspace", model + "/Log", VariableName="y", SaveFormat="Array");
add_line(model, "Drive/1", "LTspice Circuit/1");
add_line(model, "LTspice Circuit/1", "Log/1");
set_param(model, Solver="FixedStepDiscrete", FixedStep="1e-3");

set_param(model, StopTime="0.005");
straight = sim(model).y;

set_param(model, StopTime="0.002", SaveFinalState="on", SaveOperatingPoint="on", ...
    FinalStateName="op");
first = sim(model);
set_param(model, SaveFinalState="off", LoadInitialState="on", InitialState="op", StopTime="0.005");
assignin("base", "op", first.op);
second = sim(model);
set_param(model, LoadInitialState="off");
% The resumed run logs its start, the saved instant t = 2 ms, once more.
verifyEqual(t, second.y(1), first.y(end), "AbsTol", 1e-12);
resumed = [first.y; second.y(2:end)];
verifySize(t, straight, [6, 1]);
verifyEqual(t, resumed, straight, "AbsTol", 1e-12);
end

% M5: an LTspice trace as timeseries into From Workspace comes back unchanged.
function testM5TimeseriesIntoFromWorkspace(t)
rc = fullfile(t.TestData.Fixtures, "ltspice_pwl_rc_drive.cir");
r = ltspice.simulink.runWithSignals(rc, InputSignals=struct("drive", [0 0; 1e-4 0; 1.000001e-4 1; 1e-3 1]), ...
    OutputDirectory=fullfile(t.TestData.Root, "m5"));
ts = ltspice.simulink.toTimeseries(r, "V(out)");
[time, index] = unique(ts.Time);
ts = timeseries(ts.Data(index), time);
model = "m5_from_workspace";
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
new_system(model);
assignin("base", "ltspice_m5_ts", ts);
add_block("simulink/Sources/From Workspace", model + "/Trace", VariableName="ltspice_m5_ts", ...
    SampleTime="1e-4", Interpolate="on");
add_block("simulink/Sinks/To Workspace", model + "/Log", VariableName="y", SaveFormat="Array");
add_line(model, "Trace/1", "Log/1");
set_param(model, StopTime="0.001", Solver="FixedStepDiscrete", FixedStep="1e-4");
out = sim(model);
instants = (0:10)' * 1e-4;
expected = interp1(time, ts.Data, instants);
verifyEqual(t, out.y(:), expected, "AbsTol", 1e-9);
end

% M6: an .asc schematic gives what the same circuit as a netlist gives.
function testM6SchematicInput(t)
asc = fullfile(t.TestData.Fixtures, "ltspice_pwl_rc_drive.asc");
cir = fullfile(t.TestData.Fixtures, "ltspice_pwl_rc_drive.cir");
fromSchematic = builtBlockRun(t, "m6_asc", asc, "drive", "V(out)", "1", 0.002);
fromNetlist = builtBlockRun(t, "m6_cir", cir, "drive", "V(out)", "1", 0.002);
verifySize(t, fromSchematic, [3, 1]);
relative = abs(fromSchematic - fromNetlist) ./ abs(fromNetlist);
t.log(1, sprintf("M6 relative differences: %s", mat2str(relative, 3)));
verifyLessThanOrEqual(t, relative, 1e-6);
end

% Helpers

function y = builtBlockRun(t, model, netlist, inputs, traces, value, stopTime)
cleanup = onCleanup(@() closeModel(model)); %#ok<NASGU>
new_system(model);
add_block("simulink/Sources/Constant", model + "/Inputs", Value=value);
ltspice.simulink.buildBlock(model, Netlist=netlist, InputNames=inputs, OutputTraces=traces, ...
    SampleTime_s=1e-3, MaxStep_s=1e-5, Timeout_s=60, ...
    RootDirectory=fullfile(t.TestData.Root, model));
y = finish(model, "Inputs", "LTspice Circuit", stopTime);
end

function y = finish(model, source, block, stopTime)
add_block("simulink/Sinks/To Workspace", model + "/Log", VariableName="y", SaveFormat="Array");
add_line(model, source + "/1", block + "/1");
add_line(model, block + "/1", "Log/1");
set_param(model, StopTime=string(stopTime), Solver="FixedStepDiscrete", FixedStep="1e-3");
out = sim(model);
y = out.y;
end

function answer = slxMentions(file, text)
folder = string(tempname);
unzip(file, folder);
cleanup = onCleanup(@() rmdir(folder, 's')); %#ok<NASGU>
answer = false;
needles = unique([string(text), replace(string(text), "\", "/")]);
for item = dir(fullfile(folder, '**', '*'))'
    if item.isdir
        continue
    end
    content = string(fileread(fullfile(item.folder, item.name)));
    if any(contains(content, needles, "IgnoreCase", true))
        answer = true;
        return
    end
end
end

function text = quoted(value)
text = "'" + replace(string(value), "'", "''") + "'";
end

function closeModel(name)
if bdIsLoaded(name)
    close_system(name, 0);
end
end
