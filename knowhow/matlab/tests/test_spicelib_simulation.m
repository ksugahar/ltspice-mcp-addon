function tests = test_spicelib_simulation
% Guards: ltspice.SimRunner, ltspice.RunTask and ltspice.LTspice behave as
% spicelib 1.6.4's: background runs with callbacks and callback arguments,
% the ParallelSims slot limit, command-line switches placed after the
% netlist, exe_log files, editor input with its edits, task filtering,
% create_raw_file_with, ok/fail counting and LTspice.run's exit code.
% Assumes: live tests need an installed LTspice; temporary folders live
% under C:/temp because a path containing "ini" makes LTspice ignore -ini.
tests = functiontests(localfunctions);
end

function setupOnce(t)
t.TestData.OldPath = path;
addpath(fileparts(fileparts(mfilename('fullpath'))));
addpath(fullfile(fileparts(mfilename('fullpath')), "fixtures"));
end

function teardownOnce(t), path(t.TestData.OldPath); end

function setup(t)
root = "C:/temp"; [~, ~] = mkdir(root);
t.TestData.Work = string(tempname(root));
mkdir(t.TestData.Work);
end

function teardown(t)
if isfolder(t.TestData.Work), rmdir(t.TestData.Work, 's'); end
end

function file = localRc(t, name, r)
file = fullfile(t.TestData.Work, name);
writelines(["* RC step", "V1 in 0 PULSE(0 1 0 1n 1n 1 2)", "R1 in out " + r, "C1 out 0 1u", ...
    ".tran 2m", ".meas tran vend find V(out) at=2m", ".end"], file);
end

function testValidSwitchTable(t)
verifyEqual(t, ltspice.LTspice.valid_switch("-ini", "C:/x.ini"), ["-ini", "C:/x.ini"]);
verifyEqual(t, ltspice.LTspice.validSwitch("I", "C:/lib"), "-IC:/lib");
verifyEqual(t, ltspice.LTspice.validSwitch("-fastaccess"), "-FastAccess");
verifyEmpty(t, ltspice.LTspice.validSwitch("-Run"));
verifyEmpty(t, ltspice.LTspice.validSwitch("-b"));
verifyError(t, @() ltspice.LTspice.validSwitch("-bogus"), "ltspice:InvalidSwitch");
verifyEqual(t, ltspice.LTspice.raw_extension, ".raw");
runner = ltspice.SimRunner();
runner.add_command_line_switch("-ascii");
runner.addCommandLineSwitch("-I", "C:/lib");
verifyEqual(t, runner.CommandLineSwitches, ["-ascii", "-IC:/lib"]);
runner.clear_command_line_switches();
verifyEmpty(t, runner.CommandLineSwitches);
end

function testCallbackArgsValidation(t)
runner = ltspice.SimRunner();
verifyEmpty(t, runner.validate_callback_args([], {1}));
verifyError(t, @() runner.validateCallbackArgs(@(r) r, []), "ltspice:Callback");
verifyError(t, @() runner.validateCallbackArgs(@(r, l, k) k, []), "ltspice:CallbackArgs");
verifyError(t, @() runner.validateCallbackArgs(@(r, l, k) k, {1, 2}), "ltspice:CallbackArgs");
verifyEqual(t, runner.validateCallbackArgs(@(r, l, k) k, {7}), {7});
end

function testRunTaskWithoutLTspice(t)
a = ltspice.RunTask(Runno=1);
verifyEmpty(t, a.value("R1"));
verifyEmpty(t, a.get_results());
verifyEqual(t, a.Status, "pending");
seen = strings(0, 1);
    function keep(m), seen(end+1) = m; end
a.print_info(@keep, "hello");
verifyEqual(t, seen, "RunTask #1:hello");
end

function testAsyncRunWithCallbackArgs(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
netlist = localRc(t, "rc.cir", "1k");
runner = ltspice.SimRunner(OutputFolder=fullfile(t.TestData.Work, "out"));
task = runner.run(netlist, Callback=@localScale, CallbackArgs={10});
verifyClass(t, task, 'ltspice.RunTask');
verifyEqual(t, runner.runno, 1);
verifyTrue(t, runner.wait_completion(120));
verifyEqual(t, task.retcode, 0);
verifyEqual(t, task.netlist_file, fullfile(t.TestData.Work, "out", "rc_1.cir"));
verifyTrue(t, isfile(task.raw_file));
expected = 10 * (1 - exp(-2e-3 / 1e-3));
verifyEqual(t, task.get_results(), expected, AbsTol=1e-3);
task2 = runner.run(netlist, callback=@localNamed, callback_args=struct('gain', 2));
verifyEqual(t, task2.wait_results(120), 2 * (1 - exp(-2)), AbsTol=2e-4);
verifyEqual(t, runner.okSim, 2);
verifyEqual(t, runner.failSim, 0);
info = runner.sim_info();
verifyEqual(t, sort(keys(info))', [1 2]);
v = info(2); verifyEqual(t, v{1}.retcode, 0);
runner.export_sim_log("simlog.json");
verifyTrue(t, isfile(fullfile(t.TestData.Work, "out", "simlog.json")));
end

function v = localScale(raw, ~, gain)
r = ltspice.RawRead(raw); w = r.getWave("V(out)", 0); v = gain * w(end);
end

function v = localNamed(raw, ~, varargin)
o = struct(varargin{:}); r = ltspice.RawRead(raw); w = r.getWave("V(out)", 0); v = o.gain * w(end);
end

function testParallelSimsSlots(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
netlist = fullfile(t.TestData.Work, "slow.cir");
writelines(["* slow", "V1 in 0 SINE(0 1 1k)", "R1 in out 1k", "C1 out 0 1u", ".tran 0 200m 0 1u", ".end"], netlist);
runner = ltspice.SimRunner(OutputFolder=fullfile(t.TestData.Work, "out"), ParallelSims=1, Timeout=120);
first = runner.run(netlist);
verifyEqual(t, runner.active_threads(), 1);
% Timeout=0.2 s with the only slot busy: no task is created.
blocked = runner.run(netlist, Timeout=0.2);
verifyEmpty(t, blocked);
second = runner.run(netlist, WaitResource=false);
verifyClass(t, second, 'ltspice.RunTask');
verifyTrue(t, runner.waitCompletion());
verifyEqual(t, [first.retcode second.retcode], [0 0]);
verifyEqual(t, runner.okSim, 2);
verifyEqual(t, runner.runno, 3);
end

function testSwitchesAndExeLog(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
netlist = localRc(t, "rc.cir", "1k");
runner = ltspice.SimRunner(OutputFolder=fullfile(t.TestData.Work, "out"));
runner.addCommandLineSwitch("-ascii");
[raw, log] = runner.run_now(netlist, exe_log=true);
verifyTrue(t, isfile(raw) && isfile(log));
verifyFalse(t, localIsBinary(raw));
verifyTrue(t, isfile(fullfile(t.TestData.Work, "out", "rc_1.exe.log")));
% Passed switches override the runner's (here: none -> binary only if passed is empty).
[raw2, ~] = runner.runNow(netlist, Switches="-alt");
verifyTrue(t, localIsBinary(raw2));
end

function answer = localIsBinary(file)
f = fopen(file); b = fread(f, 512, '*uint8'); fclose(f); answer = any(b == 0);
end

function testEditorInputEditsAndTasks(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
source = localRc(t, "rc.cir", "1k");
runner = ltspice.SimRunner(OutputFolder=fullfile(t.TestData.Work, "out"));
for r = ["1k", "2k", "4k"]
    editor = localStandInEditor(source, r);
    runner.run(editor);
end
verifyTrue(t, runner.waitCompletion());
done = runner.tasks();
verifyNumElements(t, done, 3);
verifyEqual(t, done{2}.value("R1"), "2k");
verifyEqual(t, done{2}.edits(1).Type, "UpdateComponentValue");
picked = runner.tasks(struct('R1', {{"1k", "4k"}}));
verifyEqual(t, cellfun(@(x) x.runno, picked), [1 3]);
picked = runner.tasks(@(task) task.runno == 2);
verifyEqual(t, picked{1}.value("R1"), "2k");
verifyEqual(t, numel(runner.tasks(dictionary("R1", {"4k"}))), 1);
verifyTrue(t, runner.create_raw_file_with("merged.raw", "V(out)", struct('R1', {{"1k", "2k"}})));
merged = ltspice.RawRead(fullfile(t.TestData.Work, "out", "merged.raw"));
names = merged.getTraceNames();
verifyTrue(t, all(ismember(["V(out_1)", "V(out_2)"], names)));
w1 = merged.getTrace("V(out_1)"); w2 = merged.getTrace("V(out_2)");
verifyEqual(t, w1(end), 1 - exp(-2), AbsTol=2e-3);
verifyEqual(t, w2(end), 1 - exp(-1), AbsTol=2e-3);
runner.cleanup_files();
verifyFalse(t, isfile(done{1}.raw_file));
verifyFalse(t, isfile(done{1}.netlist_file));
end

function editor = localStandInEditor(source, r)
editor = ltspice_sim_StandInEditor(source);
editor.setR1(r);
end

function testFailedRunsAreCounted(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
bad = fullfile(t.TestData.Work, "bad.cir");
writelines(["* bad", "V1 a 0 1", "R1 a b", "Xnope a 0 missing_sub", ".tran 1m", ".end"], bad);
good = localRc(t, "rc.cir", "1k");
runner = ltspice.SimRunner(OutputFolder=fullfile(t.TestData.Work, "out"));
calls = runner.run(bad, Callback=@(r, l) 1);
onError = runner.run(bad, Callback=@(r, l) 2, CallbackOnError=true);
runner.run(good);
verifyFalse(t, runner.waitCompletion());
verifyEqual(t, [runner.okSim runner.failSim], [1 2]);
verifyNotEqual(t, calls.retcode, 0);
verifyEmpty(t, calls.get_results());
verifyEqual(t, onError.get_results(), 2);
verifyTrue(t, endsWith(calls.log_file, ".fail"));
verifyNumElements(t, runner.tasks(), 1);
end

function testLTspiceRunExitCodeInPlace(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
good = localRc(t, "rc.cir", "1k");
verifyEqual(t, ltspice.LTspice.run(good, Switches="-ascii"), 0);
verifyTrue(t, isfile(fullfile(t.TestData.Work, "rc.raw")));
verifyFalse(t, localIsBinary(fullfile(t.TestData.Work, "rc.raw")));
bad = fullfile(t.TestData.Work, "bad.cir");
writelines(["* bad", "R1 a b", ".tran 1m", ".end"], bad);
verifyNotEqual(t, ltspice.LTspice.run(bad, exe_log=true), 0);
verifyTrue(t, isfile(fullfile(t.TestData.Work, "bad.exe.log")));
end

function testCreateNetlistAndCreateFrom(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
fixture = fullfile(fileparts(mfilename('fullpath')), "fixtures", "ltspice_rc.asc");
asc = fullfile(t.TestData.Work, "ltspice_rc.asc"); copyfile(fixture, asc);
net = ltspice.LTspice.create_netlist(asc, timeout=60);
verifyEqual(t, net, fullfile(t.TestData.Work, "ltspice_rc.net"));
verifyTrue(t, isfile(net));
exe = ltspice.LTspice.spice_exe();
simulator = ltspice.LTspice.createFrom(exe);
verifyEqual(t, simulator.process_name, ltspice.LTspice.process_name());
runner = ltspice.SimRunner(Simulator=simulator);
verifyEqual(t, runner.Executable, exe);
end

function testRunBesideTheSourceKeepsOtherFiles(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
netlist = localRc(t, "rc.cir", "1k"); mine = localRc(t, "rc_1.cir", "7k");
before = {fileread(netlist), fileread(mine)};
runner = ltspice.SimRunner();
[raw, log] = runner.run_now(netlist);
verifyTrue(t, isfile(raw)); verifyTrue(t, isfile(log));
verifyTrue(t, endsWith(raw, "rc_2.raw")); verifyEqual(t, runner.runno, 2);
runner.run_now(netlist, RunFilename="rc.cir");
verifyEqual(t, runner.okSim, 2);
runner.cleanupFiles();
verifyEqual(t, {fileread(netlist), fileread(mine)}, before);
verifyEqual(t, sort(string({dir(fullfile(t.TestData.Work, "*.*")).name})), sort([".", "..", "rc.cir", "rc_1.cir"]));
end

function testChangedIncludeIsStagedAgain(t)
assumeTrue(t, ltspice.LTspice.isAvailable());
netlist = fullfile(t.TestData.Work, "top.cir"); part = fullfile(t.TestData.Work, "part.inc");
writelines(["* top", "V1 in 0 1", "R1 in out 1k", ".include part.inc", ".tran 1m", ".end"], netlist);
runner = ltspice.SimRunner(OutputFolder=fullfile(t.TestData.Work, "out"));
writelines("R2 out 0 1k", part); a = runner.run(netlist);
writelines("R2 out 0 3k", part); b = runner.run(netlist);
verifyTrue(t, runner.waitCompletion(120));
last = @(task) double(subsref(ltspice.RawRead(task.raw_file).getWave("V(out)", 0), substruct('()', {1})));
verifyEqual(t, [last(a) last(b)], [0.5 0.75], AbsTol=1e-6);
end

function testMissingOutputIsAFailure(t)
% A program that ends with 0 and writes nothing; the outputs are an earlier run's.
assumeTrue(t, ispc);
netlist = localRc(t, "rc.cir", "1k"); out = fullfile(t.TestData.Work, "out"); mkdir(out);
writelines("old", fullfile(out, "rc_1.raw")); writelines("old", fullfile(out, "rc_1.log"));
program = fullfile(t.TestData.Work, "quiet.cmd"); writelines("@exit /b 0", program);
runner = ltspice.SimRunner(OutputFolder=out, Executable=program);
task = runner.run(netlist);
verifyFalse(t, runner.waitCompletion(60));
verifyEqual(t, [runner.okSim runner.failSim], [0 1]);
verifyEqual(t, task.Status, "failed");
verifyEqual(t, [task.raw_file task.log_file], ["" ""]);
end
