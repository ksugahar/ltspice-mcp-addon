function tests = test_ltspice_log_reader
% Guards: LogReader reads .meas results of plain and .step runs the way spicelib 1.6.4's
% LTSpiceLogReader does (lower-case names, NAME_at / NAME_from / NAME_to columns, complex AC
% results, step variables and conditions, .four tables, TSV export), keeps a failed step as NaN
% at its own step, and returns the measured point for an unstepped WHEN measure.
% Assumes: the fixtures are LTspice 26.1.1 logs kept byte for byte; expected numbers were
% produced by spicelib 1.6.4 on the same files, except the documented WHEN difference.
tests = functiontests(localfunctions);
end

function setupOnce(t)
t.TestData.OldPath = path;
addpath(fileparts(fileparts(mfilename('fullpath'))));
t.TestData.Fixtures = fullfile(fileparts(mfilename('fullpath')), "fixtures");
end

function teardownOnce(t), path(t.TestData.OldPath); end

function log = localLog(t, name), log = ltspice.LTSpiceLogReader(fullfile(t.TestData.Fixtures, name)); end

function testSteppedTables(t)
log = localLog(t, "ltspice_stepped_meas.log");
verifyEqual(t, log.getMeasureNames(), ["vend"; "vend_at"; "tcross"; "vavg"; "vavg_from"; "vavg_to"]);
verifyEqual(t, log.getMeasureValuesAtSteps("vend"), [0.91791510582 0.713495194912], AbsTol=1e-12);
verifyEqual(t, log.getMeasureValuesAtSteps("vavg_to"), [0.005 0.005], AbsTol=1e-15);
verifyEqual(t, log.get_measure_value("vavg", 1), 0.429203730656, AbsTol=1e-12);
verifyEqual(t, log.getStepVars(), "r");
verifyEqual(t, log.stepsWithConditions(r=2000), 1);
verifyEqual(t, log.get_measure_value("vend", [], "r", 2000), 0.713495194912, AbsTol=1e-12);
verifyError(t, @() log.getMeasureValue("vend"), "ltspice:StepRequired");
end

function testFailedStepStaysAtItsStep(t)
log = localLog(t, "ltspice_stepped_meas.log");
values = log.getMeasureValuesAtSteps("tcross");
verifyEqual(t, values(1), 0.00321887499912, AbsTol=1e-15);
verifyTrue(t, isnan(values(2)));
verifyEqual(t, log.getMeasureTextsAtSteps("tcross"), ["0.00321887499912" "failed"]);
verifyTrue(t, isnan(log.getMeasureValue("vend", 5)));
end

function testUnsteppedLines(t)
log = localLog(t, "ltspice_log_tran_four.log");
verifyEqual(t, log.getMeasureNames(), ["vrms"; "vrms_from"; "vrms_to"; "vinrms"; "vinrms_from"; "vinrms_to"; "gain"; "tup"; "tup_at"; "v4"; "v4_at"]);
verifyEqual(t, log.getMeasureValue("vrms"), 0.499997435233, AbsTol=1e-12);
verifyEqual(t, log.getMeasureValue("vrms_from"), 0.003, AbsTol=1e-15);
verifyEqual(t, log.getMeasureValue("gain"), 0.707105490938, AbsTol=1e-12);
verifyEqual(t, log.getMeasureValue("v4"), -0.499997886623, AbsTol=1e-12);
verifyEqual(t, log.getMeasureValue("v4_at"), 0.004, AbsTol=1e-15);
% WHEN: the measured time, not the condition's 0.5 (spicelib 1.6.4 returns 0.5 here).
verifyEqual(t, log.getMeasureValue("tup"), 0.00124993951268, AbsTol=1e-15);
verifyEqual(t, log.getMeasureValue("tup_at"), 0.00124993951268, AbsTol=1e-15);
verifyFalse(t, log.hasSteps());
end

function testComplexAcResults(t)
log = localLog(t, "ltspice_log_ac.log");
verifyEqual(t, log.getMeasureValue("g1k"), complex(0.4999998212176457, -0.5000000000004157), AbsTol=1e-12);
verifyEqual(t, log.getMeasureValue("fc"), 999.999643442, AbsTol=1e-9);
stepped = localLog(t, "ltspice_log_ac_stepped.log");
verifyEqual(t, stepped.getMeasureNames(), ["g1k"; "g1k_at"; "fc"]);
verifyEqual(t, stepped.getMeasureValuesAtSteps("g1k"), [complex(0.4999998212176457, -0.5000000000004157) complex(0.19999988557942444, -0.3999999141846653)], AbsTol=1e-12);
verifyEqual(t, stepped.getMeasureValuesAtSteps("fc"), [999.999643442 499.992445399], AbsTol=1e-9);
verifyEqual(t, stepped.stepsWithParameterEqualTo("c", 318.31e-9), 1);
stepped.obtain_amplitude_and_phase_from_complex_values();
verifyEqual(t, stepped.getMeasureNames(), ["g1k"; "g1k_at"; "fc"; "g1k_mag"; "g1k_ph"]);
verifyEqual(t, stepped.getMeasureValuesAtSteps("g1k_mag"), [0.7071066547686377 0.447213467573957], AbsTol=1e-12);
verifyEqual(t, stepped.getMeasureValuesAtSteps("g1k_ph"), [-45.0000102435 -63.4349570177], AbsTol=1e-9);
end

function testFourierTable(t)
log = localLog(t, "ltspice_log_tran_four.log");
verifyNumElements(t, log.Fourier, 1);
four = log.Fourier;
verifyEqual(t, four.signal, "V(out)");
verifyEqual(t, [four.n_periods four.dc_component four.thd four.phd four.step], [1 -7.28288e-10 0.000144 0 -1], AbsTol=1e-15);
verifyEqual(t, four.harmonics.frequency.', [1000 2000 3000]);
verifyEqual(t, four.harmonics.fourier_component.', [0.7071 1.299e-09 7.098e-10], AbsTol=1e-15);
verifyEqual(t, four.harmonics.normalized_phase.', [0 37.35 -248.91], AbsTol=1e-12);
end

function testExportMatchesSpicelibLayout(t)
log = localLog(t, "ltspice_stepped_meas.log");
file = string(tempname("C:/temp")) + ".tsv";
cleanup = onCleanup(@() delete(file));
log.exportData(file);
verifyEqual(t, readlines(file, EmptyLineRule="skip"), [ ...
    join(["step" "r" "vend" "vend_at" "tcross" "vavg" "vavg_from" "vavg_to"], char(9)); ...
    join(["1" "1000" "0.91791510582" "0.005" "0.00321887499912" "0.632833867945" "0" "0.005"], char(9)); ...
    join(["2" "2000" "0.713495194912" "0.005" "failed" "0.429203730656" "0" "0.005"], char(9))]);
log.exportData(file, "UTF-8", "batch B");
lines = readlines(file, EmptyLineRule="skip");
verifyEqual(t, numel(lines), 6);
verifyTrue(t, startsWith(lines(5), "batch B" + char(9) + "1" + char(9)));
end

function testPlainRunLineAndHeaders(t)
file = string(tempname("C:/temp")) + ".log";
cleanup = onCleanup(@() delete(file));
writelines(["LTspice 26.1.1 for Windows", "tnom = 27", "solver = Normal", "vend: V(out)=0.917915 at 0.005", "fcutac=8.18166e+006 FROM 1.81834e+006 TO 1e+007"], file);
log = ltspice.LogReader(file);
verifyEqual(t, log.getMeasureNames(), ["vend"; "vend_at"; "fcutac"; "fcutac_from"; "fcutac_to"]);
verifyEqual(t, log.getMeasureValue("vend"), 0.917915, AbsTol=1e-12);
verifyEqual(t, log.getMeasureValue("fcutac"), 8.18166e6, AbsTol=1e-6);
verifyEqual(t, ltspice.LogReader(file, ReadMeasures=false).getMeasureNames(), strings(0, 1));
end

function testUtf16Log(t)
% LTspice XVII writes UTF-16 LE logs; the degree sign of complex results must survive.
file = string(tempname("C:/temp")) + ".log";
cleanup = onCleanup(@() delete(file));
text = "Circuit: * x" + char([13 10]) + "g: V(out)=(-6.02059991328dB,90°) at 1000" + char([13 10]);
fid = fopen(file, 'w'); fwrite(fid, unicode2native(char(text), 'UTF-16LE')); fclose(fid);
log = ltspice.LogReader(file);
verifyEqual(t, log.encoding, "UTF-16LE");
verifyEqual(t, log.getMeasureValue("g"), complex(0, 0.5), AbsTol=1e-9);
end

function testHistogramImage(t)
log = localLog(t, "ltspice_stepped_meas.log");
image = string(tempname("C:/temp")) + ".png";
cleanup = onCleanup(@() delete(image));
chart = log.plotHistogram("vend", [], 10, true, 3, "", image);
verifyClass(t, chart, 'matlab.graphics.chart.primitive.Histogram');
verifyTrue(t, isfile(image));
close(ancestor(chart, 'figure'));
end
