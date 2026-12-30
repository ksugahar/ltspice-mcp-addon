function tests = test_spicelib_spice_editor
% Guards: ltspice.SpiceEditor follows spicelib 1.6.4 SpiceEditor: update
% records and their merge rule, XU1:R1 edits that clone the subcircuit
% per instance, views from getSubcircuit/getSubcircuitNamed, library
% subcircuits, instructions and component parameters.
% Assumes: the ltspice_edit_* fixtures; only testLiveEditedInstance needs
% an installed LTspice.
tests = functiontests(localfunctions);
end

function setupOnce(t)
t.TestData.OldPath = path;
addpath(fileparts(fileparts(mfilename('fullpath'))));
t.TestData.Fixtures = fullfile(fileparts(mfilename('fullpath')), "fixtures");
end

function teardownOnce(t), path(t.TestData.OldPath); end

function setup(t)
t.TestData.Work = string(tempname("C:/temp"));
mkdir(t.TestData.Work);
copyfile(fullfile(t.TestData.Fixtures, "ltspice_edit_*"), t.TestData.Work);
end

function teardown(t), rmdir(t.TestData.Work, 's'); end

function e = openHier(t), e = ltspice.SpiceEditor(fullfile(t.TestData.Work, "ltspice_edit_hier.cir")); end

function u = updates(e), u = [string({e.NetlistUpdates.Name}); string({e.NetlistUpdates.Value}); string({e.NetlistUpdates.Type})]'; end

function testParametersAndRecords(t)
e = openHier(t);
verifyFalse(t, e.was_modified);
verifyEqual(t, e.getAllParameterNames(), ["GAIN"; "RR"]);
e.setParameter("rr", 2200);
verifyEqual(t, e.getParameter("rr"), "2.2k");
verifyEqual(t, e.getParameter("gain"), "2");
e.set_parameter("temp", 80);
verifyTrue(t, contains(e.Text, ".PARAM temp=80"));
e.setParameter("rr", "3.3k");
verifyEqual(t, updates(e), ["rr" "3.3k" "UpdateParameter"; "temp" "80" "AddParameter"]);
e.setParameter("gain", []);
verifyFalse(t, any(e.getAllParameterNames() == "GAIN"));
verifyEqual(t, e.NetlistUpdates(end).Type, "DeleteParameter");
verifyTrue(t, e.was_modified);
verifyTrue(t, e.resetNetlist());
verifyEmpty(t, e.NetlistUpdates);
verifyEqual(t, e.getParameter("rr"), "1k");
end

function testInstanceEditClonesSubcircuit(t)
e = openHier(t);
verifyEqual(t, e.getComponentValue("XU2:R2"), "1k");
e.setComponentValue("XU2:R2", "3k");
verifyEqual(t, e.getComponentValue("XU2"), "DIV_XU2");
verifyEqual(t, e.getComponentValue("XU1"), "DIV");
verifyEqual(t, e.getComponentValue("XU2:R2"), "3k");
verifyEqual(t, e.getComponentValue("XU1:R2"), "1k");
verifyEqual(t, sort(e.getSubcircuitNames()), ["DIV"; "DIV_XU2"]);
e.setComponentValue("XU2:R2", "4k");
verifyEqual(t, updates(e), ["CLONE(DIV)" "DIV" "CloneSubcircuit"; "XU2" "DIV_XU2" "UpdateComponentValue"; "XU2:R2" "4k" "UpdateComponentValue"]);
lines = splitlines(e.Text);
verifyLessThan(t, find(startsWith(lines, ".subckt DIV_XU2")), find(strtrim(lines) == ".end"));
verifyGreaterThan(t, find(startsWith(lines, ".subckt DIV_XU2")), find(strtrim(lines) == ".backanno"));
modified = e.modifiedSubcircuits();
verifyNumElements(t, modified, 1);
verifyEqual(t, modified{1}.name(), "DIV_XU2");
verifyTrue(t, modified{1}.was_modified);
verifySameHandle(t, modified{1}.editor, e);
e.setComponentValue("XU2", "DIV");
verifyFalse(t, any(e.getSubcircuitNames() == "DIV_XU2"));
end

function testSubcircuitView(t)
e = openHier(t);
v = e.getSubcircuit("XU1");
verifyClass(t, v, "ltspice.SpiceCircuit");
verifyEqual(t, v.getComponents(), ["R1"; "R2"]);
verifyFalse(t, v.was_modified);
v.setComponentParameters("R2", "tc", 0.001);
verifyEqual(t, e.getComponentParameters("XU1:R2").tc, "1m");
verifyEqual(t, e.NetlistUpdates(end).Name, "XU1:R2:tc");
verifyEqual(t, e.NetlistUpdates(end).Type, "AddComponentParameter");
v.addComponent("R3", ["a"; "0"], "10k");
verifyEqual(t, e.getComponentValue("XU1:R3"), "10k");
lines = splitlines(e.getSubcircuitNamed("DIV_XU1").Text);
verifyEqual(t, strtrim(lines(end)), ".ends DIV");
verifyTrue(t, v.resetNetlist());
verifyEqual(t, e.getComponentValue("XU1"), "DIV");
end

function testNamedViewEditsDefinition(t)
e = openHier(t);
d = e.getSubcircuitNamed("DIV");
d.setComponentValue("R2", "2k");
verifyEqual(t, e.getComponentValue("XU1:R2"), "2k");
verifyEqual(t, e.getComponentValue("XU2:R2"), "2k");
verifyTrue(t, d.was_modified);
verifyEqual(t, e.NetlistUpdates(end).Name, "R2");
verifyTrue(t, d.resetNetlist());
verifyEqual(t, e.getComponentValue("XU1:R2"), "1k");
end

function testLibrarySubcircuit(t)
e = openHier(t);
lib = e.getSubcircuitNamed("LIBRC");
verifyTrue(t, lib.isReadOnly());
verifyEqual(t, lib.getComponentValue("R1"), "2k");
verifyError(t, @() lib.setComponentValue("R1", "5k"), "ltspice:ReadOnlySubcircuit");
e.setComponentValue("XU3:R1", "5k");
verifyEqual(t, e.getComponentValue("XU3"), "LIBRC_XU3");
verifyTrue(t, any(e.getSubcircuitNames() == "LIBRC_XU3"));
verifyEqual(t, e.getComponentValue("XU3:C1"), "1n");
verifyEmpty(t, e.getSubcircuitNamed("NOSUCH"));
verifyEqual(t, e.findSubcktInLib("ltspice_edit_lib.lib", "LIBRC").name(), "LIBRC");
end

function testNestedInstance(t)
e = ltspice.SpiceEditor(fullfile(t.TestData.Work, "ltspice_edit_nested.cir"));
verifyEqual(t, e.getComponentValue("XA:XB:R1"), "1k");
verifyEqual(t, e.getComponentParameters("XA:XB:R1").tc, "0");
e.setComponentValue("XA:XB:R1", 5000);
verifyEqual(t, e.getComponentValue("XA:XB:R1"), "5k");
verifyEqual(t, e.getComponentValue("XA"), "OUTER_XA");
verifyEqual(t, e.getComponentValue("XA:XB"), "INNER_XB");
names = string({e.NetlistUpdates.Name});
verifyEqual(t, names, ["CLONE(OUTER)" "XA" "XA:CLONE(INNER)" "XA:XB" "XA:XB:R1"]);
saved = fullfile(t.TestData.Work, "nested_saved.cir");
e.saveNetlist(saved);
again = ltspice.SpiceEditor(saved);
verifyEqual(t, again.getComponentValue("XA:XB:R1"), "5k");
verifyEqual(t, again.getComponentValue("XA:XB"), "INNER_XB");
end

function testInstructions(t)
e = openHier(t);
e.addInstruction(".tran 1m");
verifyTrue(t, contains(e.Text, ".tran 1m"));
e.addInstruction(".ac dec 10 1 1k");
verifyFalse(t, contains(e.Text, ".tran 1m"));
verifyEqual(t, e.NetlistUpdates(end).Type, "UpdateInstruction");
e.addInstruction(".ac dec 20 1 1k");
verifyEqual(t, sum(startsWith(splitlines(e.Text), ".ac")), 1);
e.addInstruction(".save V(out)");
verifyWarning(t, @() e.addInstruction(".save V(out)"), "ltspice:DuplicateInstruction");
verifyError(t, @() e.addInstruction(".param x=1"), "ltspice:ParameterInstruction");
e.addInstruction(".meas ac g max mag(V(out))");
lines = splitlines(e.Text);
verifyLessThan(t, find(startsWith(lines, ".meas")), find(strtrim(lines) == ".backanno"));
verifyTrue(t, e.removeInstruction(".meas ac g max mag(V(out))"));
verifyFalse(t, e.removeInstruction(".nothing"));
verifyTrue(t, e.removeXInstruction("\.op"));
verifyFalse(t, contains(e.Text, ".op"));
verifyEqual(t, e.NetlistUpdates(end).Type, "DeleteInstruction");
verifyEqual(t, e.classForInstruction(".include x.lib"), "IncludeFile");
verifyEqual(t, e.classForInstruction("R1 a b 1k"), "SpiceComponent");
verifyEqual(t, e.classForInstruction(".tran 1m"), "Primitive");
verifyError(t, @() e.getSubcircuit("XU1").addInstruction(".tran 1"), "ltspice:SubcircuitInstruction");
end

function testComponentsAndAttributes(t)
e = openHier(t);
verifyEqual(t, e.getComponentValue("V1"), "1");
e.setComponentValue("V1", "PULSE(0 1 0 1n 1n 1 2)");
verifyEqual(t, e.getComponentValue("V1"), "PULSE(0 1 0 1n 1n 1 2)");
verifyEqual(t, e.getComponentNodes("V1"), ["in"; "0"]);
e.setComponentAttribute("RL", "value", 2e6);
verifyEqual(t, e.getComponentAttribute("RL", "Value"), "2Meg");
verifyEqual(t, e.getComponentFloatValue("RL"), 2e6);
verifyError(t, @() e.getComponentAttribute("RL", "tc"), "ltspice:AttributeNotFound");
e.addComponent("C9", ["out"; "0"], 1e-9);
e.addComponent("C9", ["out"; "0"], 2e-9);
verifyEqual(t, e.getComponentValue("C9"), "2n");
verifyEqual(t, sum(e.getComponents("C") == "C9"), 1);
e.removeComponent("C9");
verifyFalse(t, any(e.getComponents() == "C9"));
verifyEqual(t, e.NetlistUpdates(end).Type, "DeleteComponent");
verifyError(t, @() e.getComponentValue("R1"), "ltspice:ComponentInSubcircuit");
c = e.clone(NewName="copy");
c.setComponentValue("RL", "1");
verifyEqual(t, e.getComponentValue("RL"), "2Meg");
verifyEqual(t, c.name(), "copy");
verifyEqual(t, e.circuit_file, fullfile(t.TestData.Work, "ltspice_edit_hier.cir"));
verifyClass(t, e.simulator_lib_paths, "string");
verifyWarning(t, @() e.setCustomLibraryPaths(t.TestData.Work, "C:/does/not/exist/ltspice"), "ltspice:LibraryPath");
verifyEqual(t, e.custom_lib_paths, t.TestData.Work);
end

function testUtf16Netlist(t)
path = fullfile(t.TestData.Work, "utf16.net");
f = fopen(path, 'w'); fwrite(f, [uint8([255 254]), unicode2native(sprintf('* utf16\r\nR1 a 0 1k\r\n.end\r\n'), 'UTF-16LE')], 'uint8'); fclose(f);
e = ltspice.SpiceEditor(path);
verifyEqual(t, e.getComponentValue("R1"), "1k");
e.setComponentValue("R1", "2k");
e.saveAs(path);
again = ltspice.SpiceEditor(path);
verifyEqual(t, again.Encoding, "UTF-16LE");
verifyEqual(t, again.getComponentValue("R1"), "2k");
end

function testLiveEditedInstance(t)
assumeTrue(t, ltspice.LTspice.isAvailable(), "LTspice is not installed.");
e = openHier(t);
e.removeComponent("XU3");
e.setComponentValue("XU2:R2", "3k");
edited = fullfile(t.TestData.Work, "edited.cir");
e.saveNetlist(edited);
r = ltspice.run(edited, OutputDirectory=fullfile(t.TestData.Work, "run"));
w = r.waveform; wave = @(name) w.values(:, strcmpi(w.names, name));
rout = 1/(1/3e3 + 1/1e6); rmid = 1/(1/1e3 + 1/(1e3 + rout));
vmid = rmid/(1e3 + rmid); vout = vmid*rout/(1e3 + rout);
verifyEqual(t, wave("V(out)"), vout, RelTol=1e-6);
verifyEqual(t, wave("V(mid)"), vmid, RelTol=1e-6);
end

function testLiveEditorRun(t)
assumeTrue(t, ltspice.LTspice.isAvailable(), "LTspice is not installed.");
e = openHier(t);
e.removeComponent("XU3");
e.setComponentValue("XU1:R2", "3k");
task = e.run(RunFilename="editor_run.cir", Timeout=120);
verifyNotEmpty(t, task);
verifyTrue(t, task.wait(120));
verifyEqual(t, task.value("XU1:R2"), "3k");
verifyTrue(t, isfile(fullfile(t.TestData.Work, "editor_run.raw")));
end

function testValuesAreReadAsLTspiceReadsThem(t)
% Measured with LTspice 26 as R values.
cases = {"10u", 10e-6; "10" + char(181), 10e-6; "10" + char(956) + "F", 10e-6; "1mil", 25.4e-6; "4k7", 4700; ...
    "4R7", 4.7; "1meg5", 1.5e6; "5m3", 5.3e-3; "1e3k", 1e6; "2.", 2; "1M", 1e-3; "1kohm", 1e3; "-.5n", -0.5e-9; "1f", 1e-15};
for k = 1:size(cases, 1)
    verifyEqual(t, ltspice.internal.engineeringNumber(cases{k, 1}), cases{k, 2}, cases{k, 1}, RelTol=1e-12);
end
verifyTrue(t, isnan(ltspice.internal.engineeringNumber("{R}")));
end
