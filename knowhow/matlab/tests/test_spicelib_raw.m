function tests = test_spicelib_raw
% Guards: ltspice.RawRead, RawWrite and Trace behave like spicelib 1.6.4 on
% real LTspice output: stepped, AC, operating-point and multi-plot files,
% binary and ASCII, lazy trace reading, and RAW files written by RawWrite.
% Assumes: the fixtures are LTspice 26.1.1 output (paths replaced by
% <folder>); expected numbers were read with spicelib 1.6.4 where spicelib
% can read the file. spicelib cannot read the stepped ASCII file or the
% multi-plot ASCII file, and its ForceAxisAlignment ignores the step and
% drops the last point; for those the numbers come from the binary twins
% and from the R*C step response.
tests = functiontests(localfunctions);
end

function setupOnce(t)
t.TestData.OldPath = path;
addpath(fileparts(fileparts(mfilename('fullpath'))));
t.TestData.Fixtures = fullfile(fileparts(mfilename('fullpath')), "fixtures");
end

function teardownOnce(t), path(t.TestData.OldPath); end

function setup(t)
t.TestData.Folder = string(tempname("C:/temp")); mkdir(t.TestData.Folder);
end

function teardown(t), rmdir(t.TestData.Folder, 's'); end

function p = fixture(t, name), p = fullfile(t.TestData.Fixtures, name); end

function testSteppedBinary(t)
r = ltspice.RawRead(fixture(t, "ltspice_raw_tran_step.raw"));
verifyEqual(t, [r.encoding, r.raw_type, r.dialect], ["utf_16_le", "binary:", "ltspice"]);
verifyEqual(t, [r.nPoints, r.nVariables], [59, 6]);
verifyEqual(t, r.flags, ["real", "forward", "stepped"]);
verifyTrue(t, r.has_axis);
verifyEqual(t, [r.steps.r], [1000, 3000]);
verifyEqual(t, r.get_steps(), [0 1]);
verifyEqual(t, r.getSteps(r=3000), 1);
verifyEqual(t, r.get_steps(struct("r", 1000)), 0);
verifyEqual(t, [r.getLen(0), r.getLen(1)], [30, 29]);
axis1 = r.getAxis(1);
verifyEqual(t, axis1(2), 4.999999980020986e-12, AbsTol=1e-25);
verifyEqual(t, axis1(end), 4.9999999999999996e-06, AbsTol=1e-20);
verifyEqual(t, lastOf(r.getWave("V(out)", 0)), double(single(0.98923063)), AbsTol=1e-8);
verifyEqual(t, lastOf(r.get_wave("V(out)", 1)), double(single(0.7763074)), AbsTol=1e-8);
verifyEqual(t, r.getRawProperty("plotname"), "Transient Analysis");
verifyEqual(t, r.raw_params.Command, "Linear Technology Corporation LTspice");
verifyClass(t, r.axis, "ltspice.Trace");
verifyEqual(t, r.axis.WhatType, "time");
trace = r.get_trace("v(OUT)");
verifyEqual(t, [trace.Name, trace.NumericalType], ["V(out)", "real"]);
verifyEqual(t, trace.get_len(1), 29);
verifyError(t, @() r.getWave("V(out)", 2), "ltspice:StepOutOfRange");
end

function testSteppedAsciiMatchesBinary(t)
a = ltspice.RawRead(fixture(t, "ltspice_raw_tran_step_ascii.raw"));
b = ltspice.RawRead(fixture(t, "ltspice_raw_tran_step.raw"));
verifyEqual(t, [a.encoding, a.raw_type], ["utf_8", "values:"]);
verifyEqual(t, [a.steps.r], [1000, 3000]);
for step = 0:1
    verifyEqual(t, a.getAxis(step), b.getAxis(step), RelTol=1e-12);
    verifyEqual(t, a.getWave("V(out)", step), b.getWave("V(out)", step), AbsTol=1e-6);
end
end

function testAcAndBackannotation(t)
r = ltspice.RawRead(fixture(t, "ltspice_raw_ac.raw"));
verifyEqual(t, r.getPlotName(), "AC Analysis");
verifyEqual(t, r.flags, ["complex", "forward", "log"]);
verifyEqual(t, r.get_steps(), 0);
verifyEmpty(t, r.steps);
w = r.getWave("V(out)");
verifyEqual(t, w(4), 0.9960676824071726-0.0625847782705717i, AbsTol=1e-15);
f = r.getAxis();
verifyEqual(t, f(4), 10000.000000000002, AbsTol=1e-9);
verifyEqual(t, r.backannotations, "x1 a b");
verifyEqual(t, r.getRawProperty("Backannotation"), "x1 a b");
verifyEqual(t, r.get_trace("Ix(x1:a)").WhatType, "subckt_current");
verifyError(t, @() r.getRawProperty("NoSuchHeader"), "ltspice:RawPropertyNotFound");
end

function testOperatingPoint(t)
r = ltspice.RawRead(fixture(t, "ltspice_raw_op.raw"));
verifyFalse(t, r.has_axis);
verifyEmpty(t, r.axis);
verifyError(t, @() r.getAxis(), "ltspice:NoAxis");
verifyEqual(t, r.get_len(), 1);
verifyEqual(t, r.getWave("V(out)"), 3.75);
verifyEqual(t, r.getWave("I(R1)"), 0.0012499999720603228, AbsTol=1e-18);
verifyEqual(t, r.getWave(0), 5);
end

function testSteppedOperatingPoint(t)
r = ltspice.RawRead(fixture(t, "ltspice_raw_op_step.raw"));
% No log beside the file: spicelib numbers the runs.
verifyEqual(t, [r.steps.run], [1, 2]);
verifyEqual(t, r.getSteps(run=2), 1);
% Without an axis spicelib returns the whole trace whatever the step.
verifyEqual(t, r.getWave("V(out)", 1), [2.5; 3.75]);
verifyEqual(t, r.getWave("r"), [1000; 3000]);
verifyEqual(t, r.getLen(), 2);
end

function testMultiPlotBinary(t)
checkMultiPlot(t, ltspice.RawRead(fixture(t, "ltspice_raw_multiplot_binary.raw")), "utf_16_le");
end

function testMultiPlotAscii(t)
checkMultiPlot(t, ltspice.RawRead(fixture(t, "ltspice_raw_multiplot_ascii.raw")), "utf_8");
end

function checkMultiPlot(t, r, encoding)
verifyEqual(t, r.encoding, encoding);
verifyEqual(t, r.get_nr_plots(), 2);
verifyEqual(t, r.get_plot_names(), ["Transient Analysis", "AC Analysis"]);
verifyEqual(t, r.getPlotName(), "Transient Analysis");
verifyEqual(t, r.nPoints, 26);
verifyEqual(t, lastOf(r.getWave("V(out)")), double(single(0.9169029)), AbsTol=1e-7);
p = r.plots;
verifyEqual(t, numel(p), 2);
verifyEqual(t, p(2).getPlotName(), "AC Analysis");
verifyEqual(t, p(2).nPoints, 10);
verifyEqual(t, lastOf(p(2).getWave("V(out)")), 0.024704523031857644-0.15522309613464763i, AbsTol=1e-15);
verifyEqual(t, lastOf(p(2).getAxis()), 1e6, AbsTol=1e-6);
end

function testTracesToRead(t)
file = fixture(t, "ltspice_raw_ac.raw");
r = ltspice.RawRead(file, "V(out)");
verifyEqual(t, r.Data.names, ["frequency", "V(out)"]);
verifyEqual(t, r.get_trace_names(), ["frequency", "V(in)", "V(out)", "I(V1)", "Ix(x1:a)", "Ix(x1:b)"]);
full = ltspice.RawRead(file);
verifyEqual(t, r.getWave("V(in)"), full.getWave("V(in)"));
verifyEqual(t, r.get_trace("I(V1)").Data, full.getTrace("I(V1)"));
verifyEqual(t, ltspice.RawRead(file, traces_to_read="V(in), V(out)").Data.names, ["frequency", "V(in)", "V(out)"]);
verifyEqual(t, numel(ltspice.RawRead(file, TracesToRead="*").Data.names), 6);
verifyError(t, @() ltspice.RawRead(file, dialect="spectre"), "ltspice:RawDialect");
verifyEqual(t, ltspice.RawRead(file, dialect="LTspice").dialect, "ltspice");
end

function testWriteLayoutsRoundTrip(t)
tr = ltspice.RawRead(fixture(t, "ltspice_raw_tran_step.raw"));
ac = ltspice.RawRead(fixture(t, "ltspice_raw_ac.raw"));
fast = fullfile(t.TestData.Folder, "fast.raw");
w = ltspice.RawWrite(); w.addTracesFromRaw(tr, ["V(out)", "I(C1)"], step=1); w.save(fast);
r = ltspice.RawRead(fast);
% spicelib 1.6.4 reads this file as: real forward fastaccess, utf_16_le, 29 points, V(out)(end)=0.7763074.
verifyEqual(t, [r.flags, r.encoding], ["real", "forward", "fastaccess", "utf_16_le"]);
verifyEqual(t, r.getAxis(), tr.getAxis(1));
verifyEqual(t, r.getWave("V(out)"), tr.getWave("V(out)", 1));
verifyEqual(t, r.getWave("I(C1)"), tr.getWave("I(C1)", 1));
point = fullfile(t.TestData.Folder, "point.raw");
w = ltspice.RawWrite(FastAccess=false); w.add_traces_from_raw(tr, "V(out)"); w.save(point);
r = ltspice.RawRead(point);
verifyEqual(t, r.flags, ["real", "forward"]);
verifyEqual(t, r.getWave("V(out)"), tr.getWave("V(out)", 0));
complexFile = fullfile(t.TestData.Folder, "ac.raw");
w = ltspice.RawWrite(); w.addTracesFromRaw(ac, ["V(out)", "V(in)"]); w.save(complexFile);
r = ltspice.RawRead(complexFile);
% Complex data is written point by point, so the file does not claim fast access.
verifyEqual(t, r.flags, ["complex", "forward", "log"]);
verifyEqual(t, r.getWave("V(out)"), ac.getWave("V(out)"));
asciiFile = fullfile(t.TestData.Folder, "ac_ascii.raw");
w = ltspice.RawWrite(Format="ascii"); w.addTracesFromRaw(ac, "V(out)"); w.save(asciiFile);
r = ltspice.RawRead(asciiFile);
verifyEqual(t, [r.raw_type, r.encoding], ["values:", "utf_8"]);
verifyEqual(t, r.getWave("V(out)"), ac.getWave("V(out)"));
utf8 = fullfile(t.TestData.Folder, "utf8.raw");
w = ltspice.RawWrite(encoding="utf-8"); w.addTracesFromRaw(tr, "V(out)"); w.save(utf8);
verifyEqual(t, ltspice.RawRead(utf8).encoding, "utf_8");
end

function testMergeStepsWithTags(t)
tr = ltspice.RawRead(fixture(t, "ltspice_raw_tran_step.raw"));
file = fullfile(t.TestData.Folder, "merged.raw");
w = ltspice.RawWrite();
w.addTracesFromRaw(tr, "V(out)", AddTag=0, step=0);
w.addTracesFromRaw(tr, "V(out)", add_tag=1, step=1, ForceAxisAlignment=true);
w.save(file);
r = ltspice.RawRead(file);
verifyEqual(t, r.get_trace_names(), ["time", "V(out_0)", "V(out_1)"]);
% The union of both time axes (30 and 29 points) has 40 distinct points.
verifyEqual(t, r.nPoints, 40);
x = r.getAxis(); a = r.getWave("V(out_0)"); b = r.getWave("V(out_1)");
verifyEqual(t, x(10), 1.2799999948853724e-09, AbsTol=1e-22);
% Same as spicelib at this point for the first run.
verifyEqual(t, a(10), double(single(8.188506e-07)), RelTol=1e-6);
verifyEqual(t, b(10), 2.73033379e-07, RelTol=1e-6);
verifyEqual(t, [a(end), b(end)], [double(single(0.98923063)), double(single(0.7763074))], AbsTol=1e-7);
% R=3k charges slower than R=1k: the second run must not repeat the first.
verifyLessThan(t, b(10), a(10));
end

function testRenameAndHandMadeTraces(t)
tr = ltspice.RawRead(fixture(t, "ltspice_raw_tran_step.raw"));
w = ltspice.RawWrite(); w.addTracesFromRaw(tr, "V(out)", rename_format="{}_{run}", run="a");
verifyEqual(t, w.getTrace(1).Name, "V(out_a)");
w.addTracesFromRaw(tr, "I(C1)", RenameFormat="cap");
verifyEqual(t, w.get_trace("I(cap)").Name, "I(cap)");
time = ltspice.Trace("time", [0; 1e-6; 2e-6]);
verifyEqual(t, [time.WhatType, time.NumericalType], ["time", "double"]);
v = ltspice.Trace("V(x)", [0.5; 0.25; 1/3]);
verifyEqual(t, [v.WhatType, v.NumericalType], ["voltage", "real"]);
verifyError(t, @() ltspice.Trace("frequency", [1; 2]), "ltspice:TraceNumericalType");
file = fullfile(t.TestData.Folder, "hand.raw");
w = ltspice.RawWrite("Hand made"); w.addTrace(time); w.add_trace(v); w.save(file);
r = ltspice.RawRead(file);
% spicelib reads it as plot "Hand made", flags real fastaccess, V(x)(end)=0.33333334.
verifyEqual(t, r.getPlotName(), "Hand made");
verifyEqual(t, r.getWave("V(x)"), double(single([0.5; 0.25; 1/3])));
verifyEqual(t, r.getAxis(), [0; 1e-6; 2e-6]);
verifyError(t, @() w.addTrace(ltspice.Trace("V(y)", [1; 2])), "ltspice:TraceLength");
ac = ltspice.RawRead(fixture(t, "ltspice_raw_ac.raw"));
verifyError(t, @() w.addTracesFromRaw(ac, "V(out)"), "ltspice:RawTypeMismatch");
w2 = ltspice.RawWrite(); w2.addTracesFromRaw(tr, "V(out)");
verifyError(t, @() w2.addTracesFromRaw(tr, "V(in)", step=1), "ltspice:RawAxisMismatch");
end

function testLiveBinaryMatchesAscii(t)
assumeTrue(t, ltspice.LTspice.isAvailable(), "LTspice is not installed.");
exe = ltspice.findExecutable();
for format = ["binary", "ascii"]
    folder = fullfile(t.TestData.Folder, format); mkdir(folder);
    cir = fullfile(folder, "rc.cir");
    writelines(["* RC stepped", "V1 in 0 PULSE(0 1 0 1u 1u 1 2)", "R1 in out {R}", "C1 out 0 1n", ...
        ".step param R list 1k 2k", ".tran 0 4u 0 0.5u", ".end"], cir);
    args = "-b"; if format == "ascii", args = "-b -ascii"; end
    [status, out] = system(sprintf('"%s" %s "%s"', exe, args, cir));
    assertEqual(t, status, 0, out);
    raws.(format) = ltspice.RawRead(fullfile(folder, "rc.raw"));
end
verifyEqual(t, [raws.binary.steps.r], [1000, 2000]);
verifyEqual(t, [raws.ascii.steps.r], [1000, 2000]);
for step = 0:1
    tau = [1e-6, 2e-6]; x = raws.binary.getAxis(step); v = raws.binary.getWave("V(out)", step);
    verifyEqual(t, raws.ascii.getWave("V(out)", step), v, AbsTol=1e-6);
    % Response to a 1 us ramp, after the ramp: 1 - (tau/Tr)(e^(Tr/tau)-1)e^(-t/tau).
    tr = 1e-6; expected = 1 - tau(step + 1) / tr * (exp(tr / tau(step + 1)) - 1) * exp(-x(end) / tau(step + 1));
    verifyEqual(t, v(end), expected, AbsTol=2e-3);
end
end

function v = lastOf(x), v = x(end); end

function testDifferentAxesAreNotMerged(t)
folder = string(tempname("C:/temp")); mkdir(folder); c = onCleanup(@() rmdir(folder, 's'));
axes = {[0 1 2 3], [0 1 2.5 3], [0 1 2 3]}; files = folder + "/" + ["a" "b" "c"] + ".raw";
for k = 1:3
    w = ltspice.RawWrite(); w.addTrace(ltspice.Trace("time", axes{k})); w.addTrace(ltspice.Trace("V(x)", axes{k})); w.save(files(k));
end
w = ltspice.RawWrite(); w.addTracesFromRaw(ltspice.RawRead(files(1)), "V(x)");
b = ltspice.RawRead(files(2));
verifyError(t, @() w.addTracesFromRaw(b, "V(x)", AddTag="b"), "ltspice:RawAxisMismatch");
w.addTracesFromRaw(ltspice.RawRead(files(3)), "V(x)", AddTag="c");
w.addTracesFromRaw(b, "V(x)", AddTag="b", ForceAxisAlignment=true);
verifyEqual(t, w.getTrace("V(x_b)").Data, w.getTrace(0).Data, AbsTol=1e-6);
end

function testComplexTraceNeedsAComplexFile(t)
w = ltspice.RawWrite(); w.addTrace(ltspice.Trace("time", [0 1]));
verifyError(t, @() w.addTrace(ltspice.Trace("V(x)", [1+2i 3])), "ltspice:RawTypeMismatch");
w = ltspice.RawWrite(); w.addTrace(ltspice.Trace("frequency", [1 2], "frequency", "complex"));
w.addTrace(ltspice.Trace("V(x)", [1+2i 3]));
verifyEqual(t, numel(w.Traces), 2);
end
