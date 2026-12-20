function tests = test_ltspice_log_reader
% Guards: LogReader reads .meas results from a plain run and from the step
% tables a .step run writes, keeping a failed step as NaN at its own step.
% Assumes: the fixture is an LTspice 26.1.1 log of a two-step RC run.
tests = functiontests(localfunctions);
end

function setupOnce(t)
t.TestData.OldPath = path;
addpath(fileparts(fileparts(mfilename('fullpath'))));
t.TestData.Fixture = fullfile(fileparts(mfilename('fullpath')), "fixtures", "ltspice_stepped_meas.log");
end

function teardownOnce(t), path(t.TestData.OldPath); end

function testSteppedValues(t)
log = ltspice.LTSpiceLogReader(t.TestData.Fixture);
verifyEqual(t, log.getMeasureValuesAtSteps("vend"), [0.91791510582 0.713495194912], AbsTol=1e-12);
verifyEqual(t, log.get_measure_value("vavg", 1), 0.429203730656, AbsTol=1e-12);
verifyEqual(t, log.getMeasureNames(), ["vend"; "tcross"; "vavg"]);
end

function testFailedStepStaysAtItsStep(t)
log = ltspice.LogReader(t.TestData.Fixture);
values = log.getMeasureValuesAtSteps("tcross");
verifyEqual(t, values(1), 0.00321887499912, AbsTol=1e-15);
verifyTrue(t, isnan(values(2)));
verifyTrue(t, isnan(log.getMeasureValue("vend", 5)));
end

function testPlainRunLine(t)
file = string(tempname("C:/temp")) + ".log";
cleanup = onCleanup(@() delete(file));
writelines(["LTspice 26.1.1 for Windows", "vend: V(out)=0.917915 at 0.005"], file);
log = ltspice.LogReader(file);
verifyEqual(t, log.getMeasureValue("vend"), 0.917915, AbsTol=1e-12);
verifyEqual(t, log.getMeasureValuesAtSteps("vend"), 0.917915, AbsTol=1e-12);
end
